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
	"sync"
	"sync/atomic"
	"time"
)

//go:embed payload.tar.gz
var payloadData []byte

//go:embed payload.sha256
var payloadSHA256Raw string

var (
	appName    = "PyVSM"
	appVersion = "0.6.0"
)

func payloadHash() string {
	return strings.TrimSpace(payloadSHA256Raw)
}

func main() {
	hash := payloadHash()
	setupConsole(os.Args[1:])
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
		case "--self-test":
			dir, err := ensureExtracted(hash)
			if err != nil {
				fmt.Fprintf(os.Stderr, "SELF-TEST FAILED (extract): %v\n", err)
				os.Exit(1)
			}
			code, err := runSelfTest(dir)
			if err != nil {
				fmt.Fprintf(os.Stderr, "SELF-TEST FAILED: %v\n", err)
				os.Exit(1)
			}
			os.Exit(code)
		}
	}

	cacheDir, err := ensureExtracted(hash)
	if err != nil {
		fail(fmt.Sprintf("%s startup failed: %v", appName, err))
	}

	code, err := launchApp(cacheDir, os.Args[1:])
	if err != nil {
		fail(fmt.Sprintf("%s launch failed: %v", appName, err))
	}
	os.Exit(code)
}

// fail ends the program with a message where the user can see it.
func fail(text string) {
	if usable(os.Stderr) {
		fmt.Fprintln(os.Stderr, text)
	} else {
		showError(text)
	}
	os.Exit(1)
}

// countingReader tells how much of the payload is unpacked.
type countingReader struct {
	*bytes.Reader
	size int64
}

func (r countingReader) percent() int64 {
	return 100 * (r.size - int64(r.Len())) / max(r.size, 1)
}

// tail keeps the end of what a program without a console writes, for an error message.
type tail struct{ data []byte }

func (t *tail) Write(p []byte) (int, error) {
	t.data = append(t.data, p...)
	if len(t.data) > 1500 {
		t.data = t.data[len(t.data)-1500:]
	}
	return len(p), nil
}

func resolveCacheDir(hash string) (string, error) {
	shortHash := hash
	if len(shortHash) > 16 {
		shortHash = shortHash[:16]
	}
	// Always a folder of its own: a damaged one is removed, and that must never hit files of the user.
	if custom := strings.TrimSpace(os.Getenv("PYVSM_CACHE_DIR")); custom != "" {
		return filepath.Join(custom, shortHash), nil
	}
	if exe, err := os.Executable(); err == nil {
		exeDir := filepath.Dir(exe)
		if _, statErr := os.Stat(filepath.Join(exeDir, ".portable")); statErr == nil {
			return filepath.Join(exeDir, ".pyvsm-cache", shortHash), nil
		}
	}
	base, err := os.UserCacheDir()
	if err != nil || base == "" {
		// Not the shared temporary folder: another user could have put a program there for this one to run.
		return "", errors.New("no home folder is known to unpack into; set PYVSM_CACHE_DIR to a folder of your own")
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
	var entries, cmCount int
	var hasPython, hasPySide6, hasNumpy, hasPyqtgraph, hasPyvsmMain, hasChcPlant, hasNgspice bool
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
		case name == "native/libngspice/ngspice.dll" || name == "native/libngspice/libngspice-0.dll" ||
			name == "native/libngspice/libngspice.so.0" || name == "native/libngspice/libngspice.dylib":
			hasNgspice = true
		case strings.HasPrefix(name, "native/libngspice/cm/") && strings.HasSuffix(name, ".cm"):
			cmCount++
		}
	}
	if !hasPython || !hasPySide6 || !hasNumpy || !hasPyqtgraph || !hasPyvsmMain || !hasChcPlant {
		return fmt.Errorf("missing required payload components: python=%v PySide6=%v numpy=%v pyqtgraph=%v pyvsm=%v chcPlant=%v",
			hasPython, hasPySide6, hasNumpy, hasPyqtgraph, hasPyvsmMain, hasChcPlant)
	}
	fmt.Printf("VERIFY OK: %s %s (%s/%s) entries=%d ngspice=%v codemodels=%d sha256=%s\n",
		appName, appVersion, runtime.GOOS, runtime.GOARCH, entries, hasNgspice, cmCount, actualHash)
	return nil
}

func ensureExtracted(expectedHash string) (string, error) {
	cacheDir, err := resolveCacheDir(expectedHash)
	if err != nil {
		return "", err
	}
	ready := func() bool {
		b, err := os.ReadFile(filepath.Join(cacheDir, ".ready"))
		if err != nil || strings.TrimSpace(string(b)) != expectedHash {
			return false
		}
		_, err = os.Stat(pythonBinary(cacheDir)) // a cleaning tool may have been here
		return err == nil
	}
	if ready() {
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

	// Thousands of files take half a minute on a slow disk, long before a window can open.
	fmt.Fprintf(os.Stderr, "%s %s: unpacking for the first start, this can take a minute...\n", appName, appVersion)
	var percent atomic.Int64
	if !usable(os.Stderr) {
		defer showNotice(func() string {
			return fmt.Sprintf("%s %s: unpacking for the first start... %d %%", appName, appVersion, percent.Load())
		})()
	}
	if err := extractTarGz(payloadData, tmpDir, &percent); err != nil {
		return "", err
	}
	if err := os.WriteFile(filepath.Join(tmpDir, ".ready"), []byte(expectedHash+"\n"), 0o644); err != nil {
		return "", fmt.Errorf("write ready marker: %w", err)
	}

	if err := os.Rename(tmpDir, cacheDir); err != nil {
		if ready() { // another start was faster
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

func extractTarGz(data []byte, dest string, percent *atomic.Int64) error {
	source := countingReader{bytes.NewReader(data), int64(len(data))}
	gz, err := gzip.NewReader(source)
	if err != nil {
		return fmt.Errorf("gzip open: %w", err)
	}
	defer gz.Close()

	absDest, err := filepath.Abs(dest)
	if err != nil {
		return err
	}
	destPrefix := absDest + string(os.PathSeparator)

	// Virus scanners look at every new file, so most of the time is waiting: write several at once.
	files := make(chan unpackedFile)
	var writers sync.WaitGroup
	var failed atomic.Pointer[error]
	for i := 0; i < writersAtOnce; i++ {
		writers.Add(1)
		go func() {
			defer writers.Done()
			for f := range files {
				if err := f.write(); err != nil {
					failed.CompareAndSwap(nil, &err)
				}
			}
		}()
	}
	links, err := readTar(tar.NewReader(gz), files, absDest, destPrefix, func() bool {
		percent.Store(source.percent())
		return failed.Load() == nil
	})
	close(files)
	writers.Wait()
	if first := failed.Load(); first != nil {
		return *first
	}
	if err != nil {
		return err
	}
	// Last, so that no file is written through a link.
	for _, l := range links {
		_ = os.Remove(l.target)
		if err := os.Symlink(l.to, l.target); err != nil {
			return fmt.Errorf("symlink %s -> %s: %w", l.target, l.to, err)
		}
	}
	return nil
}

const writersAtOnce = 8

type link struct{ target, to string }

type unpackedFile struct {
	target string
	mode   os.FileMode
	data   []byte
}

func (f unpackedFile) write() error {
	if err := os.WriteFile(f.target, f.data, f.mode); err != nil {
		return fmt.Errorf("write %s: %w", f.target, err)
	}
	if runtime.GOOS != "windows" {
		_ = os.Chmod(f.target, f.mode)
	}
	return nil
}

// readTar makes the folders, hands the files to `files` and returns the links; it ends early when goOn says so.
func readTar(tr *tar.Reader, files chan<- unpackedFile, absDest, destPrefix string, goOn func() bool) ([]link, error) {
	var links []link
	made := map[string]bool{}
	folder := func(path string) error {
		if made[path] {
			return nil
		}
		made[path] = true
		if err := os.MkdirAll(path, 0o755); err != nil {
			return fmt.Errorf("mkdir %s: %w", path, err)
		}
		return nil
	}
	for goOn() {
		hdr, err := tr.Next()
		if errors.Is(err, io.EOF) {
			break
		}
		if err != nil {
			return nil, fmt.Errorf("tar read: %w", err)
		}
		cleanRel := filepath.Clean(filepath.FromSlash(hdr.Name))
		if cleanRel == "." || cleanRel == "" {
			continue
		}
		target := filepath.Join(absDest, cleanRel)
		if !strings.HasPrefix(target, destPrefix) {
			return nil, fmt.Errorf("unsafe tar entry path: %s", hdr.Name)
		}

		switch hdr.Typeflag {
		case tar.TypeDir:
			if err := folder(target); err != nil {
				return nil, err
			}
		case tar.TypeSymlink:
			if err := folder(filepath.Dir(target)); err != nil {
				return nil, err
			}
			links = append(links, link{target, hdr.Linkname})
		case tar.TypeReg:
			if err := folder(filepath.Dir(target)); err != nil {
				return nil, err
			}
			mode := os.FileMode(hdr.Mode) & 0o777
			if mode == 0 {
				mode = 0o644
			}
			if runtime.GOOS == "windows" {
				mode |= 0o600
			}
			data := make([]byte, hdr.Size)
			if _, err := io.ReadFull(tr, data); err != nil {
				return nil, fmt.Errorf("tar read %s: %w", hdr.Name, err)
			}
			files <- unpackedFile{target, mode, data}
		}
	}
	return links, nil
}

func findBundledNgspice(cacheDir string) (libPath string, libDir string, cmDir string) {
	libDir = filepath.Join(cacheDir, "native", "libngspice")
	var names []string
	switch runtime.GOOS {
	case "windows":
		names = []string{"ngspice.dll", "libngspice-0.dll"}
	case "darwin":
		names = []string{"libngspice.dylib"}
	default:
		names = []string{"libngspice.so.0", "libngspice.so"}
	}
	for _, n := range names {
		cand := filepath.Join(libDir, n)
		if _, err := os.Stat(cand); err == nil {
			libPath = cand
			break
		}
	}
	cmCand := filepath.Join(libDir, "cm")
	if _, err := os.Stat(filepath.Join(cmCand, "analog.cm")); err == nil {
		cmDir = cmCand
	}
	return libPath, libDir, cmDir
}

func setEnvKey(env []string, key, value string) []string {
	prefix := key + "="
	for i, kv := range env {
		if runtime.GOOS == "windows" {
			if strings.HasPrefix(strings.ToUpper(kv), strings.ToUpper(prefix)) {
				env[i] = prefix + value
				return env
			}
		} else if strings.HasPrefix(kv, prefix) {
			env[i] = prefix + value
			return env
		}
	}
	return append(env, prefix+value)
}

func prependPathEnv(env []string, key, dir string) []string {
	sep := string(os.PathListSeparator)
	existing := os.Getenv(key)
	if existing == "" {
		return setEnvKey(env, key, dir)
	}
	return setEnvKey(env, key, dir+sep+existing)
}

func buildRuntimeEnv(cacheDir string, forceBundledNgspice bool) []string {
	env := append([]string{}, os.Environ()...)
	env = setEnvKey(env, "PYTHONNOUSERSITE", "1")
	env = setEnvKey(env, "PYTHONUTF8", "1")
	env = setEnvKey(env, "PYVSM_MONOLITH", "1")
	env = setEnvKey(env, "PYVSM_BUNDLE_DIR", cacheDir)

	libPath, libDir, cmDir := findBundledNgspice(cacheDir)
	if libPath != "" {
		if forceBundledNgspice || strings.TrimSpace(os.Getenv("NGSPICE_LIBRARY_PATH")) == "" {
			env = setEnvKey(env, "NGSPICE_LIBRARY_PATH", libPath)
		}
		if cmDir != "" && (forceBundledNgspice || strings.TrimSpace(os.Getenv("NGSPICE_CODE_MODEL_DIR")) == "") {
			env = setEnvKey(env, "NGSPICE_CODE_MODEL_DIR", cmDir)
		}
		switch runtime.GOOS {
		case "windows":
			env = prependPathEnv(env, "PATH", libDir)
		case "darwin":
			env = prependPathEnv(env, "DYLD_LIBRARY_PATH", libDir)
		default:
			env = prependPathEnv(env, "LD_LIBRARY_PATH", libDir)
		}
	}
	return env
}

func pythonBinary(cacheDir string) string {
	if runtime.GOOS == "windows" {
		return filepath.Join(cacheDir, "runtime", "python.exe")
	}
	return filepath.Join(cacheDir, "runtime", "bin", "python3")
}

func runSelfTest(cacheDir string) (int, error) {
	cmd := exec.Command(pythonBinary(cacheDir), "-I", "-m", "pyvsm.selftest")
	cmd.Stdin = os.Stdin
	cmd.Stdout = os.Stdout
	cmd.Stderr = os.Stderr
	env := buildRuntimeEnv(cacheDir, true)
	env = setEnvKey(env, "QT_QPA_PLATFORM", "offscreen")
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

func launchApp(cacheDir string, userArgs []string) (int, error) {
	args := make([]string, 0, len(userArgs)+3)
	args = append(args, "-I", "-m", "pyvsm")
	args = append(args, userArgs...)

	cmd := exec.Command(pythonBinary(cacheDir), args...)
	cmd.Env = buildRuntimeEnv(cacheDir, false)
	cmd.SysProcAttr = childAttributes()
	// Started by a double click the streams lead nowhere, and a child cannot inherit them.
	if usable(os.Stdin) {
		cmd.Stdin = os.Stdin
	}
	if usable(os.Stdout) {
		cmd.Stdout = os.Stdout
	}
	var lost tail
	if usable(os.Stderr) {
		cmd.Stderr = os.Stderr
	} else {
		cmd.Stderr = &lost
		cmd.WaitDelay = 2 * time.Second
	}
	allowForeground()

	err := cmd.Run()
	if cmd.ProcessState != nil && cmd.ProcessState.ExitCode() != 0 && !usable(os.Stderr) {
		showError(fmt.Sprintf("%s ended with an error.\n\n%s", appName, strings.TrimSpace(string(lost.data))))
	}
	if err == nil || errors.Is(err, exec.ErrWaitDelay) {
		return cmd.ProcessState.ExitCode(), nil
	}
	var exitErr *exec.ExitError
	if errors.As(err, &exitErr) {
		return exitErr.ExitCode(), nil
	}
	return 1, err
}
