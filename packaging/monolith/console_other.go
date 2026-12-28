//go:build !windows

package main

import (
	"os"
	"syscall"
)

// Only Windows opens a console for a program that is started by a double click.
var hasConsole = true

func setupConsole([]string)                    {}
func usable(f *os.File) bool                   { return f != nil }
func childAttributes() *syscall.SysProcAttr    { return nil }
func allowForeground()                         {}
func showError(string)                         {}
func showNotice(func() string) (finish func()) { return func() {} }
