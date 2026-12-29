package main

import "fmt"

// Exit codes. Each one stands for one class of start-up failure.
const (
	ExitOK                = 0
	ExitUnhealthy         = 1
	ExitUsage             = 2
	ExitMissingVariable   = 10
	ExitInvalidValue      = 11
	ExitPostfixRejected   = 12
	ExitUnsafeClient      = 13
	ExitSecretUnusable    = 14
	ExitRuntimeLayout     = 15
	messagePrefix         = "postfix-init: "
	warningPrefix         = "WARNING: "
	startingMessage       = "starting Postfix"
	overrideValueRedacted = "(value not shown)"
)

// initError carries the exit code together with the message.
// path is what the message is about, if that is a file or directory.
type initError struct {
	code int
	msg  string
	path string
}

func (e *initError) Error() string { return e.msg }

func fail(code int, format string, args ...any) error {
	return &initError{code: code, msg: fmt.Sprintf(format, args...)}
}

// failAt is fail for a message about a path, whose owner explainOwner looks at.
func failAt(code int, path, format string, args ...any) error {
	return &initError{code: code, msg: fmt.Sprintf(format, args...), path: path}
}

// pathOf returns the path that err is about, or nothing.
func pathOf(err error) string {
	if e, ok := err.(*initError); ok {
		return e.path
	}
	return ""
}

// exitCode returns the code to leave with for err. An error without a code is a
// layout problem: it is always the result of an unexpected file system failure.
func exitCode(err error) int {
	if err == nil {
		return ExitOK
	}
	if e, ok := err.(*initError); ok {
		return e.code
	}
	return ExitRuntimeLayout
}
