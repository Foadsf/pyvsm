package main

import (
	"os"
	"runtime"
	"strings"
	"syscall"
	"time"
	"unsafe"
)

// The program is a console program, so that --simulate, --self-test and the others work in a terminal.
// A double click must not open a console all the same: Windows 11 24H2 and later read that from the
// manifest that build_monolith.py adds, on older versions the console is closed at once.

const createNoWindow = 0x08000000

var (
	kernel32 = syscall.NewLazyDLL("kernel32.dll")
	user32   = syscall.NewLazyDLL("user32.dll")
	gdi32    = syscall.NewLazyDLL("gdi32.dll")

	hasConsole = true
)

func consoleProcesses() uintptr {
	var ids [2]uint32
	n, _, _ := kernel32.NewProc("GetConsoleProcessList").Call(uintptr(unsafe.Pointer(&ids[0])), 2)
	return n
}

// usable reports whether a standard stream leads anywhere: a terminal, a file or a pipe.
func usable(f *os.File) bool {
	if f == nil {
		return false
	}
	kind, err := syscall.GetFileType(syscall.Handle(f.Fd()))
	return err == nil && kind != 0
}

func setupConsole(args []string) {
	command := false
	for _, a := range args {
		command = command || strings.HasPrefix(a, "-")
	}
	if !command && consoleProcesses() == 1 { // made for this process alone
		kernel32.NewProc("FreeConsole").Call()
	}
	hasConsole = consoleProcesses() > 0
	if !hasConsole && command && !usable(os.Stdout) {
		// A shortcut to `--hil-server`, say: its output and its end need a console.
		if ok, _, _ := kernel32.NewProc("AllocConsole").Call(); ok != 0 {
			hasConsole = true
			if in, err := os.OpenFile("CONIN$", os.O_RDWR, 0); err == nil {
				os.Stdin = in
			}
			if out, err := os.OpenFile("CONOUT$", os.O_RDWR, 0); err == nil {
				os.Stdout, os.Stderr = out, out
			}
		}
	}
}

// childAttributes keeps the console program python.exe from opening a console of its own.
func childAttributes() *syscall.SysProcAttr {
	if hasConsole {
		return nil
	}
	return &syscall.SysProcAttr{CreationFlags: createNoWindow}
}

func allowForeground() {
	user32.NewProc("AllowSetForegroundWindow").Call(^uintptr(0)) // the window belongs to python.exe
}

func showError(text string) {
	body, _ := syscall.UTF16PtrFromString(strings.ReplaceAll(text, "\x00", ""))
	title, _ := syscall.UTF16PtrFromString(appName)
	const iconError, setForeground = 0x10, 0x10000
	user32.NewProc("MessageBoxW").Call(0, uintptr(unsafe.Pointer(body)), uintptr(unsafe.Pointer(title)), iconError|setForeground)
}

// showNotice shows a line of text in a small window until the returned function is called.
func showNotice(text func() string) func() {
	stop, stopped := make(chan struct{}), make(chan struct{})
	go func() {
		defer close(stopped)
		runtime.LockOSThread() // a window belongs to the thread that made it
		defer runtime.UnlockOSThread()
		const width, height = 520, 90
		const popup, border, visible, center, middle = 0x80000000, 0x00800000, 0x10000000, 0x1, 0x200
		metric := user32.NewProc("GetSystemMetrics")
		screenW, _, _ := metric.Call(0)
		screenH, _, _ := metric.Call(1)
		class, _ := syscall.UTF16PtrFromString("STATIC")
		shown := text()
		caption, _ := syscall.UTF16PtrFromString(shown)
		window, _, _ := user32.NewProc("CreateWindowExW").Call(0, uintptr(unsafe.Pointer(class)), uintptr(unsafe.Pointer(caption)),
			popup|border|visible|center|middle, (screenW-width)/2, (screenH-height)/2, width, height, 0, 0, 0, 0)
		if window == 0 {
			<-stop
			return
		}
		face, _ := syscall.UTF16PtrFromString("Segoe UI")
		font, _, _ := gdi32.NewProc("CreateFontW").Call(20, 0, 0, 0, 400, 0, 0, 0, 1, 0, 0, 5, 0, uintptr(unsafe.Pointer(face)))
		const setFont, remove = 0x30, 1
		user32.NewProc("SendMessageW").Call(window, setFont, font, 1)
		peek, dispatch := user32.NewProc("PeekMessageW"), user32.NewProc("DispatchMessageW")
		var message [8]uint64 // MSG is 48 bytes
		for {
			for {
				if more, _, _ := peek.Call(uintptr(unsafe.Pointer(&message)), 0, 0, 0, remove); more == 0 {
					break
				}
				dispatch.Call(uintptr(unsafe.Pointer(&message)))
			}
			if now := text(); now != shown {
				shown = now
				caption, _ = syscall.UTF16PtrFromString(now)
				user32.NewProc("SetWindowTextW").Call(window, uintptr(unsafe.Pointer(caption)))
			}
			select {
			case <-stop:
				user32.NewProc("DestroyWindow").Call(window)
				gdi32.NewProc("DeleteObject").Call(font)
				return
			case <-time.After(50 * time.Millisecond):
			}
		}
	}()
	return func() { close(stop); <-stopped }
}
