package main

import (
	"fmt"
	"os"
	"os/exec"
	"os/signal"
	"path/filepath"
)

func main() {
	exe, err := os.Executable()
	if err == nil {
		root := filepath.Dir(exe)
		args := append([]string{"-E", "-s", "-B", "-X", "utf8", filepath.Join(root, "lasdeploy.py")}, os.Args[1:]...)
		cmd := exec.Command(filepath.Join(root, "runtime", "python.exe"), args...)
		cmd.Stdin, cmd.Stdout, cmd.Stderr = os.Stdin, os.Stdout, os.Stderr
		// Windows delivers Ctrl-C and Ctrl-Break to the child in the same console.
		// Let Python handle them; the launcher only waits and returns its status.
		signal.Notify(make(chan os.Signal, 1), os.Interrupt)
		err = cmd.Run()
		if err == nil {
			return
		}
		if exit, ok := err.(*exec.ExitError); ok {
			os.Exit(exit.ExitCode())
		}
	}
	fmt.Fprintln(os.Stderr, "LASDeploy: could not start bundled Python:", err)
	os.Exit(1)
}
