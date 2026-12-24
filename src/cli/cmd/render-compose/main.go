// Command render-compose prints the release Compose stack for a version.
// CI uses it to attach the GitHub Release `compose.yaml` asset, so the
// published file and the one `openfactory up` generates come from the exact
// same renderer.
package main

import (
	"flag"
	"fmt"
	"os"

	"github.com/marianditt/openfactory/cli/internal/assets"
)

func main() {
	dev := flag.Bool("dev", false, "render the local build-based stack")
	flag.Parse()
	if flag.NArg() != 1 {
		fmt.Fprintln(os.Stderr, "usage: render-compose [-dev] <version>")
		os.Exit(2)
	}
	if *dev {
		fmt.Print(assets.DevCompose(flag.Arg(0)))
		return
	}
	fmt.Print(assets.ReleaseCompose(flag.Arg(0)))
}
