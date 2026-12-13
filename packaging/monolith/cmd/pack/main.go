package main

import (
	"archive/tar"
	"compress/gzip"
	"crypto/sha256"
	"encoding/hex"
	"flag"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"sort"
	"time"
)

func main() {
	srcDir := flag.String("src", "", "Source portable directory to pack")
	outTar := flag.String("out", "payload.tar.gz", "Output tar.gz path")
	outSha := flag.String("sha", "payload.sha256", "Output sha256 file path")
	flag.Parse()

	if *srcDir == "" {
		fmt.Fprintln(os.Stderr, "-src is required")
		os.Exit(2)
	}

	absSrc, err := filepath.Abs(*srcDir)
	if err != nil {
		fmt.Fprintf(os.Stderr, "resolve src: %v\n", err)
		os.Exit(1)
	}

	var relPaths []string
	err = filepath.Walk(absSrc, func(p string, info os.FileInfo, walkErr error) error {
		if walkErr != nil {
			return walkErr
		}
		if p == absSrc {
			return nil
		}
		rel, err := filepath.Rel(absSrc, p)
		if err != nil {
			return err
		}
		relPaths = append(relPaths, rel)
		return nil
	})
	if err != nil {
		fmt.Fprintf(os.Stderr, "walk %s: %v\n", absSrc, err)
		os.Exit(1)
	}
	sort.Strings(relPaths)

	f, err := os.Create(*outTar)
	if err != nil {
		fmt.Fprintf(os.Stderr, "create %s: %v\n", *outTar, err)
		os.Exit(1)
	}

	hasher := sha256.New()
	mw := io.MultiWriter(f, hasher)
	gz, err := gzip.NewWriterLevel(mw, gzip.BestCompression)
	if err != nil {
		_ = f.Close()
		fmt.Fprintf(os.Stderr, "gzip writer: %v\n", err)
		os.Exit(1)
	}
	tw := tar.NewWriter(gz)
	fixedTime := time.Unix(0, 0).UTC()

	var count int
	for _, rel := range relPaths {
		full := filepath.Join(absSrc, rel)
		info, err := os.Lstat(full)
		if err != nil {
			fmt.Fprintf(os.Stderr, "lstat %s: %v\n", full, err)
			os.Exit(1)
		}
		slashName := filepath.ToSlash(rel)

		var linkTarget string
		if info.Mode()&os.ModeSymlink != 0 {
			linkTarget, err = os.Readlink(full)
			if err != nil {
				fmt.Fprintf(os.Stderr, "readlink %s: %v\n", full, err)
				os.Exit(1)
			}
		}

		hdr, err := tar.FileInfoHeader(info, linkTarget)
		if err != nil {
			fmt.Fprintf(os.Stderr, "tar header %s: %v\n", full, err)
			os.Exit(1)
		}
		hdr.Name = slashName
		hdr.ModTime = fixedTime
		hdr.AccessTime = fixedTime
		hdr.ChangeTime = fixedTime
		hdr.Uid = 0
		hdr.Gid = 0
		hdr.Uname = ""
		hdr.Gname = ""
		if info.IsDir() && slashName[len(slashName)-1] != '/' {
			hdr.Name = slashName + "/"
		}

		if err := tw.WriteHeader(hdr); err != nil {
			fmt.Fprintf(os.Stderr, "write header %s: %v\n", slashName, err)
			os.Exit(1)
		}
		if info.Mode().IsRegular() {
			rf, err := os.Open(full)
			if err != nil {
				fmt.Fprintf(os.Stderr, "open %s: %v\n", full, err)
				os.Exit(1)
			}
			if _, err := io.Copy(tw, rf); err != nil {
				_ = rf.Close()
				fmt.Fprintf(os.Stderr, "copy %s: %v\n", full, err)
				os.Exit(1)
			}
			_ = rf.Close()
		}
		count++
	}

	if err := tw.Close(); err != nil {
		fmt.Fprintf(os.Stderr, "close tar: %v\n", err)
		os.Exit(1)
	}
	if err := gz.Close(); err != nil {
		fmt.Fprintf(os.Stderr, "close gzip: %v\n", err)
		os.Exit(1)
	}
	if err := f.Close(); err != nil {
		fmt.Fprintf(os.Stderr, "close file: %v\n", err)
		os.Exit(1)
	}

	sum := hex.EncodeToString(hasher.Sum(nil))
	if err := os.WriteFile(*outSha, []byte(sum+"\n"), 0o644); err != nil {
		fmt.Fprintf(os.Stderr, "write sha256: %v\n", err)
		os.Exit(1)
	}

	st, _ := os.Stat(*outTar)
	mb := float64(st.Size()) / (1024.0 * 1024.0)
	fmt.Printf("Packed %d entries -> %s (%.2f MB) sha256=%s\n", count, *outTar, mb, sum)
}
