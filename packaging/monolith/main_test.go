package main

import (
	"archive/tar"
	"bytes"
	"compress/gzip"
	"os"
	"path/filepath"
	"runtime"
	"strings"
	"testing"
)

const hash = "0123456789abcdef0123456789abcdef"

func python() string {
	if runtime.GOOS == "windows" {
		return "runtime/python.exe"
	}
	return "runtime/bin/python3"
}

// payload replaces the embedded one with an archive of these files, for one test.
func payload(t *testing.T, files map[string]string) {
	var buffer bytes.Buffer
	gz := gzip.NewWriter(&buffer)
	tw := tar.NewWriter(gz)
	for name, text := range files {
		if err := tw.WriteHeader(&tar.Header{Name: name, Mode: 0o644, Size: int64(len(text)), Typeflag: tar.TypeReg}); err != nil {
			t.Fatal(err)
		}
		if _, err := tw.Write([]byte(text)); err != nil {
			t.Fatal(err)
		}
	}
	tw.Close()
	gz.Close()
	before := payloadData
	payloadData = buffer.Bytes()
	t.Cleanup(func() { payloadData = before })
}

func TestFilesInTheChosenFolderSurvive(t *testing.T) {
	dir := t.TempDir()
	mine := filepath.Join(dir, "thesis.txt")
	if err := os.WriteFile(mine, []byte("years of work"), 0o644); err != nil {
		t.Fatal(err)
	}
	t.Setenv("PYVSM_CACHE_DIR", dir)
	payload(t, map[string]string{python(): "interpreter", "runtime/a/b.txt": "b"})
	got, err := ensureExtracted(hash)
	if err != nil {
		t.Fatal(err)
	}
	if text, err := os.ReadFile(mine); err != nil || string(text) != "years of work" {
		t.Fatalf("the user's file: %q %v", text, err)
	}
	if text, err := os.ReadFile(filepath.Join(got, "runtime", "a", "b.txt")); err != nil || string(text) != "b" {
		t.Fatalf("unpacked file: %q %v", text, err)
	}
	if left, _ := filepath.Glob(filepath.Join(dir, ".extract-*")); len(left) != 0 {
		t.Fatalf("left behind: %v", left)
	}
}

func TestADamagedCopyIsUnpackedAgain(t *testing.T) {
	t.Setenv("PYVSM_CACHE_DIR", t.TempDir())
	payload(t, map[string]string{python(): "interpreter"})
	dir, err := ensureExtracted(hash)
	if err != nil {
		t.Fatal(err)
	}
	if err := os.Remove(pythonBinary(dir)); err != nil {
		t.Fatal(err)
	}
	if _, err := ensureExtracted(hash); err != nil {
		t.Fatal(err)
	}
	if _, err := os.Stat(pythonBinary(dir)); err != nil {
		t.Fatal(err)
	}
}

func TestNoEntryLeavesTheFolder(t *testing.T) {
	dir := t.TempDir()
	t.Setenv("PYVSM_CACHE_DIR", filepath.Join(dir, "cache"))
	payload(t, map[string]string{"../../escaped.txt": "x"})
	if _, err := ensureExtracted(hash); err == nil || !strings.Contains(err.Error(), "unsafe") {
		t.Fatalf("got %v", err)
	}
	if _, err := os.Stat(filepath.Join(dir, "escaped.txt")); err == nil {
		t.Fatal("written outside")
	}
}

func TestWithoutAHomeNothingIsUnpackedIntoTheSharedFolder(t *testing.T) {
	for _, name := range []string{"PYVSM_CACHE_DIR", "LocalAppData", "HOME", "XDG_CACHE_HOME"} {
		t.Setenv(name, "")
	}
	if dir, err := resolveCacheDir(hash); err == nil {
		t.Fatalf("unpacks into %s", dir)
	}
}
