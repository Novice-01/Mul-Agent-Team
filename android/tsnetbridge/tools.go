//go:build tools

// This file keeps golang.org/x/mobile in go.mod.
// gomobile bind requires the module dependency, but `go mod tidy` would drop it
// because no normal build imports it. The tools build tag prevents that.
package tsnetbridge

import _ "golang.org/x/mobile/bind"
