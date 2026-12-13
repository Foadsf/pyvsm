package main

import (
	"archive/tar"
	"bytes"
	"compress/gzip"
	"crypto/sha256"
	_ "embed"
	"encoding/hex"
	"errors"
	"fmt"
	"io"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"strings"
)

//go:embed payload.tar.gz
var payloadData []byte

//go:embed payload.sha256
var payloadSHA256Raw string

var (
	appName    = "PyVSM"
	appVersion = "0.1.0"
)

func payloadHash() string {
	return strings.TrimSpace(payloadSHA256Raw)
}

func main() {
	hash := payloadHash()
	if len(os.Args) > 1 {
		switch os.Args[1] {
		case "--version":
			fmt.Printf("%s %s (%s/%s) payload-sha256=%s payload-bytes=%d\n",
				appName, appVersion, runtime.GOOS, runtime.GOARCH, hash, len(payloadData))
			os.Exit(0)
		case "--verify":
			if err := verifyEmbedded(hash); err != nil {
				fmt.Fprintf(os.Stderr, "VERIFY FAILED: %v\n", err)
				os.Exit(1)
			}
			os.Exit(0)
		case "--extract-only":
			dir, err := ensureExtracted(hash)
			if err != nil {
				fmt.Fprintf(os.Stderr, "%s extraction failed: %v\n", appName, err)
				os.Exit(1)
			}
			fmt.Println(dir)
			os.Exit(0)
		}
	}

	cacheDir, err := ensureExtracted(hash)
	if err != nil {
		fmt.Fprintf(os.Stderr, "%s startup failed: %v\n", appName, err)
		os.Exit(1)
	}

	code, err := launchApp(cacheDir, os.Args[1:])
	if err != nil {
		fmt.Fprintf(os.Stderr, "%s launch failed: %v\n", appName, err)
		os.Exit(1)
	}
	os.Exit(code)
}

func resolveCacheDir(hash string) (string, error) {
	if custom := strings.TrimSpace(os.Getenv("PYVSM_CACHE_DIR")); custom != "" {
		return custom, nil
	}
	shortHash := hash
	if len(shortHash) > 16 {
		shortHash = shortHash[:16]
	}
	if exe, err := os.Executable(); err == nil {
		exeDir := filepath.Dir(exe)
		if _, statErr := os.Stat(filepath.Join(exeDir, ".portable")); statErr == nil {
			return filepath.Join(exeDir, ".pyvsm-cache", shortHash), nil
		}
	}
	base, err := os.UserCacheDir()
	if err != nil || base == "" {
		base = os.TempDir()
	}
	if runtime.GOOS == "linux" {
		return filepath.Join(base, "pyvsm", "bundle", shortHash), nil
	}
	return filepath.Join(base, "PyVSM", "bundle", shortHash), nil
}

func verifyEmbedded(expectedHash string) error {
	sum := sha256.Sum256(payloadData)
	actualHash := hex.EncodeToString(sum[:])
	if !strings.EqualFold(actualHash, expectedHash) {
		return fmt.Errorf("sha256 mismatch: expected %s got %s", expectedHash, actualHash)
	}

	gz, err := gzip.NewReader(bytes.NewReader(payloadData))
	if err != nil {
		return fmt.Errorf("gzip open: %w", err)
	}
	defer gz.Close()

	tr := tar.NewReader(gz)
	var entries int
	var hasPython, hasPySide6, hasNumpy, hasPyqtgraph, hasPyvsmMain, hasChcPlant bool
	pythonRel := "runtime/bin/python3"
	if runtime.GOOS == "windows" {
		pythonRel = "runtime/python.exe"
	}
	for {
		hdr, err := tr.Next()
		if errors.Is(err, io.EOF) {
			break
		}
		if err != nil {
			return fmt.Errorf("tar read: %w", err)
		}
		entries++
		name := filepath.ToSlash(strings.TrimPrefix(hdr.Name, "./"))
		switch {
		case name == pythonRel:
			hasPython = true
		case strings.Contains(name, "site-packages/PySide6/__init__.py"):
			hasPySide6 = true
		case strings.Contains(name, "site-packages/numpy/__init__.py"):
			hasNumpy = true
		case strings.Contains(name, "site-packages/pyqtgraph/__init__.py"):
			hasPyqtgraph = true
		case strings.HasSuffix(name, "site-packages/pyvsm/__main__.py"):
			hasPyvsmMain = true
		case strings.HasSuffix(name, "site-packages/pyvsm/mcu/examples/ATMEGA328P/chc102_hmi/chc102_hmi_plant.json"):
			hasChcPlant = true
		}
	}
	if !hasPython || !hasPySide6 || !hasNumpy || !hasPyqtgraph || !hasPyvsmMain || !hasChcPlant {
		return fmt.Errorf("missing required payload components: python=%v PySide6=%v numpy=%v pyqtgraph=%v pyvsm=%v chcPlant=%v",
			hasPython, hasPySide6, hasNumpy, hasPyqtgraph, hasPyvsmMain, hasChcPlant)
	}
	fmt.Printf("VERIFY OK: %s %s (%s/%s) entries=%d sha256=%s\n",
		appName, appVersion, runtime.GOOS, runtime.GOARCH, entries, actualHash)
	return nil
}

func ensureExtracted(expectedHash string) (string, error) {
	cacheDir, err := resolveCacheDir(expectedHash)
	if err != nil {
		return "", err
	}
	readyFile := filepath.Join(cacheDir, ".ready")
	if b, err := os.ReadFile(readyFile); err == nil && strings.TrimSpace(string(b)) == expectedHash {
		return cacheDir, nil
	}

	parent := filepath.Dir(cacheDir)
	if err := os.MkdirAll(parent, 0o755); err != nil {
		return "", fmt.Errorf("mkdir cache parent: %w", err)
	}

	tmpDir, err := os.MkdirTemp(parent, ".extract-*")
	if err != nil {
		return "", fmt.Errorf("mktemp extract dir: %w", err)
	}
	cleanupTmp := true
	defer func() {
		if cleanupTmp {
			_ = os.RemoveAll(tmpDir)
		}
	}()

	if err := extractTarGz(payloadData, tmpDir); err != nil {
		return "", err
	}
	if err := os.WriteFile(filepath.Join(tmpDir, ".ready"), []byte(expectedHash+"\n"), 0o644); err != nil {
		return "", fmt.Errorf("write ready marker: %w", err)
	}

	if err := os.Rename(tmpDir, cacheDir); err != nil {
		// Another process may have raced and finished extraction first.
		if b, rErr := os.ReadFile(readyFile); rErr == nil && strings.TrimSpace(string(b)) == expectedHash {
			return cacheDir, nil
		}
		_ = os.RemoveAll(cacheDir)
		if err2 := os.Rename(tmpDir, cacheDir); err2 != nil {
			return "", fmt.Errorf("activate cache dir: %w", err2)
		}
	}
	cleanupTmp = false
	return cacheDir, nil
}

func extractTarGz(data []byte, dest string) error {
	gz, err := gzip.NewReader(bytes.NewReader(data))
	if err != nil {
		return fmt.Errorf("gzip open: %w", err)
	}
	defer gz.Close()

	absDest, err := filepath.Abs(dest)
	if err != nil {
		return err
	}
	destPrefix := absDest + string(os.PathSeparator)

	tr := tar.NewReader(gz)
	for {
		hdr, err := tr.Next()
		if errors.Is(err, io.EOF) {
			break
		}
		if err != nil {
			return fmt.Errorf("tar read: %w", err)
		}
		cleanRel := filepath.Clean(filepath.FromSlash(hdr.Name))
		if cleanRel == "." || cleanRel == "" {
			continue
		}
		target := filepath.Join(absDest, cleanRel)
		if !strings.HasPrefix(target, destPrefix) {
			return fmt.Errorf("unsafe tar entry path: %s", hdr.Name)
		}

		switch hdr.Typeflag {
		case tar.TypeDir:
			if err := os.MkdirAll(target, 0o755); err != nil {
				return fmt.Errorf("mkdir %s: %w", target, err)
			}
		case tar.TypeSymlink:
			if err := os.MkdirAll(filepath.Dir(target), 0o755); err != nil {
				return fmt.Errorf("mkdir parent %s: %w", target, err)
			}
			_ = os.Remove(target)
			if err := os.Symlink(hdr.Linkname, target); err != nil {
				return fmt.Errorf("symlink %s -> %s: %w", target, hdr.Linkname, err)
			}
		case tar.TypeReg, tar.TypeRegA:
			if err := os.MkdirAll(filepath.Dir(target), 0o755); err != nil {
				return fmt.Errorf("mkdir parent %s: %w", target, err)
			}
			mode := os.FileMode(hdr.Mode) & 0o777
			if mode == 0 {
				mode = 0o644
			}
			if runtime.GOOS == "windows" {
				mode |= 0o600
			}
			out, err := os.OpenFile(target, os.O_CREATE|os.O_TRUNC|os.O_WRONLY, mode)
			if err != nil {
				return fmt.Errorf("create %s: %w", target, err)
			}
			if _, err := io.Copy(out, tr); err != nil {
				_ = out.Close()
				return fmt.Errorf("write %s: %w", target, err)
			}
			if err := out.Close(); err != nil {
				return fmt.Errorf("close %s: %w", target, err)
			}
			if runtime.GOOS != "windows" {
				_ = os.Chmod(target, mode)
			}
		}
	}
	return nil
}

func launchApp(cacheDir string, userArgs []string) (int, error) {
	pythonExe := filepath.Join(cacheDir, "runtime", "bin", "python3")
	if runtime.GOOS == "windows" {
		pythonExe = filepath.Join(cacheDir, "runtime", "python.exe")
	}

	args := make([]string, 0, len(userArgs)+3)
	args = append(args, "-I", "-m", "pyvsm")
	args = append(args, userArgs...)

	cmd := exec.Command(pythonExe, args...)
	cmd.Stdin = os.Stdin
	cmd.Stdout = os.Stdout
	cmd.Stderr = os.Stderr
	env := append(os.Environ(),
		"PYTHONNOUSERSITE=1",
		"PYTHONUTF8=1",
		"PYVSM_MONOLITH=1",
		"PYVSM_BUNDLE_DIR="+cacheDir,
	)
	cmd.Env = env

	err := cmd.Run()
	if err == nil {
		return 0, nil
	}
	var exitErr *exec.ExitError
	if errors.As(err, &exitErr) {
		return exitErr.ExitCode(), nil
	}
	return 1, err
}
