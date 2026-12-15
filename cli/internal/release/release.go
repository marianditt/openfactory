// Package release talks to GitHub releases: the latest version, asset
// downloads, checksum verification, and the CLI's atomic self-replacement.
package release

import (
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"io"
	"net/http"
	"os"
	"path/filepath"
	"runtime"
	"strconv"
	"strings"
	"time"

	"github.com/marianditt/openfactory/cli/internal/product"
)

const apiBase = "https://api.github.com"

// Release is one published release with its downloadable assets.
type Release struct {
	TagName string
	URL     string
	Assets  map[string]string
}

func fetchJSON(path string, out any) error {
	req, err := http.NewRequest(http.MethodGet, apiBase+path, nil)
	if err != nil {
		return err
	}
	req.Header.Set("Accept", "application/vnd.github+json")
	req.Header.Set("User-Agent", "openfactory")
	client := &http.Client{Timeout: 20 * time.Second}
	response, err := client.Do(req)
	if err != nil {
		return err
	}
	defer response.Body.Close()
	if response.StatusCode >= 400 {
		return fmt.Errorf("%s returned %s", path, response.Status)
	}
	return json.NewDecoder(response.Body).Decode(out)
}

// Latest returns the newest published release.
func Latest() (*Release, error) {
	var payload struct {
		TagName string `json:"tag_name"`
		HTMLURL string `json:"html_url"`
		Assets  []struct {
			Name               string `json:"name"`
			BrowserDownloadURL string `json:"browser_download_url"`
		} `json:"assets"`
	}
	if err := fetchJSON("/repos/"+product.RepoSlug+"/releases/latest", &payload); err != nil {
		return nil, err
	}
	if payload.TagName == "" {
		return nil, fmt.Errorf("no published release found")
	}
	release := &Release{TagName: payload.TagName, URL: payload.HTMLURL, Assets: map[string]string{}}
	for _, asset := range payload.Assets {
		release.Assets[asset.Name] = asset.BrowserDownloadURL
	}
	return release, nil
}

// AssetName is the published CLI binary for the running platform.
func AssetName() string { return fmt.Sprintf("openfactory-%s-%s", runtime.GOOS, runtime.GOARCH) }

// ParseSemver turns a version tag like "v1.2.3" into comparable integers.
func ParseSemver(tag string) ([3]int, bool) {
	var version [3]int
	parts := strings.Split(strings.TrimPrefix(strings.TrimPrefix(tag, "v"), "V"), ".")
	if len(parts) > 3 {
		return version, false
	}
	for index, part := range parts {
		value, err := strconv.Atoi(part)
		if err != nil {
			return version, false
		}
		version[index] = value
	}
	return version, true
}

// Newer reports whether candidate is a strictly newer release than current.
// Unparseable versions (a dev build) never compare as newer.
func Newer(candidate, current string) bool {
	left, leftOK := ParseSemver(candidate)
	right, rightOK := ParseSemver(current)
	if !leftOK || !rightOK {
		return false
	}
	for index := 0; index < 3; index++ {
		if left[index] != right[index] {
			return left[index] > right[index]
		}
	}
	return false
}

// Download fetches an asset into memory.
func (r *Release) Download(asset string) ([]byte, error) {
	url := r.Assets[asset]
	if url == "" {
		return nil, fmt.Errorf("release %s has no %s asset", r.TagName, asset)
	}
	client := &http.Client{Timeout: 5 * time.Minute}
	response, err := client.Get(url)
	if err != nil {
		return nil, err
	}
	defer response.Body.Close()
	if response.StatusCode >= 400 {
		return nil, fmt.Errorf("%s returned %s", asset, response.Status)
	}
	return io.ReadAll(response.Body)
}

// Checksum returns the expected sha256 for an asset from checksums.txt.
func (r *Release) Checksum(asset string) (string, error) {
	raw, err := r.Download("checksums.txt")
	if err != nil {
		return "", err
	}
	for _, line := range strings.Split(string(raw), "\n") {
		fields := strings.Fields(line)
		if len(fields) == 2 && fields[1] == asset {
			return fields[0], nil
		}
	}
	return "", fmt.Errorf("%s is not covered by checksums.txt", asset)
}

func sha256Hex(data []byte) string {
	sum := sha256.Sum256(data)
	return hex.EncodeToString(sum[:])
}

// SelfReplace atomically replaces the running binary with the given content.
// The checksum is verified before anything is written; the swap itself is a
// rename next to the current executable, which never leaves a half-written
// binary behind.
func SelfReplace(data []byte) error {
	exe, err := os.Executable()
	if err != nil {
		return err
	}
	exe, err = filepath.EvalSymlinks(exe)
	if err != nil {
		return err
	}
	info, err := os.Stat(exe)
	if err != nil {
		return err
	}
	temp := exe + ".new"
	if err := os.WriteFile(temp, data, info.Mode().Perm()); err != nil {
		return err
	}
	if err := os.Rename(temp, exe); err != nil {
		os.Remove(temp)
		return err
	}
	return nil
}

// FetchVerifiedBinary downloads the release binary for this platform and
// verifies it against the published checksum.
func FetchVerifiedBinary(r *Release) ([]byte, error) {
	asset := AssetName()
	data, err := r.Download(asset)
	if err != nil {
		return nil, err
	}
	expected, err := r.Checksum(asset)
	if err != nil {
		return nil, err
	}
	if actual := sha256Hex(data); actual != expected {
		return nil, fmt.Errorf("checksum mismatch for %s (want %s, got %s)", asset, expected, actual)
	}
	return data, nil
}
