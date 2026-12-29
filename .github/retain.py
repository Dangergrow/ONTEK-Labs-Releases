"""Keep the latest stable Windows download and one other recent published version."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile

from publish import API, REPO, api, check, gh, validate, verify_assets, version


def published():
    pages = json.loads(gh("api", "--paginate", "--slurp", API + "/releases?per_page=100"))
    return [r for page in pages for r in page]


def plan(rows, latest, manifest):
    releases = sorted((r for r in rows if not r["draft"]),
                      key=lambda r: version(r["tag_name"]), reverse=True)
    tags = [r["tag_name"] for r in releases]
    check(len(set(tags)) == len(tags) and len(tags) >= 2, "Need two distinct published releases")
    check(tags[0] == "v" + manifest["version"], "Unexpected newest release")
    check(releases[0]["prerelease"] is (not manifest["publishLatest"]), "Channel mismatch")
    stable = next((r for r in releases if not r["prerelease"]), None)
    check(stable and stable["id"] == latest["id"], "Latest stable changed")
    other = next(r for r in releases if r != stable)
    return [stable, other], [r for r in releases if r not in (stable, other)]


def inspect_release(r):
    tag = r["tag_name"]
    version(tag)
    name = f"ONTEK-Labs-{tag[1:]}-win-x64-Setup.exe"
    check(sorted(a["name"] for a in r["assets"]) == [name, "SHA256SUMS.txt"],
          f"Unexpected files for {tag}")
    ref = api("/git/ref/tags/" + tag)["object"]
    check(ref["type"] == "commit" and ref["sha"] == r["target_commitish"], f"Moved tag {tag}")
    return name


def verify_download(r, manifest):
    name = inspect_release(r)
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / name
        subprocess.run(["curl", "--proto", "=https", "-fsSL", "--max-time", "120",
                        "--retry", "3", "-o", str(path),
                        f"https://github.com/{REPO}/releases/download/{r['tag_name']}/{name}"], check=True)
        with path.open("rb") as f:
            digest = hashlib.file_digest(f, "sha256").hexdigest()
        size = path.stat().st_size
        if r["tag_name"] == "v" + manifest["version"]:
            check((size, digest) == (manifest["size"], manifest["sha256"]), "Manifest mismatch")
        sums = f"{digest}  {name}\n".encode()
        verify_assets(r, r["tag_name"], {name: (size, digest),
                      "SHA256SUMS.txt": (len(sums), hashlib.sha256(sums).hexdigest())},
                      False, r["prerelease"])
        gh("attestation", "verify", str(path), "--repo", REPO,
           "--signer-workflow", REPO + "/.github/workflows/publish.yml")
        print("Verified", r["tag_name"], size, digest, flush=True)


def guard(latest):
    check(api("/branches/main")["commit"]["sha"] == os.environ["GITHUB_SHA"], "Main changed")
    check(api("/releases/latest")["id"] == latest["id"], "Latest changed")


def run():
    check(os.environ["GITHUB_REPOSITORY"] == REPO and os.environ["GITHUB_REF"] == "refs/heads/main",
          "Expected release repository main")
    manifest = json.loads(Path(".github/release.json").read_text(encoding="utf-8"))
    validate(manifest)
    latest = api("/releases/latest")
    keep, old = plan(published(), latest, manifest)
    for r in keep:
        verify_download(r, manifest)
    removed = 0
    for r in reversed(old):
        path = "/releases/" + str(int(r["id"]))
        current = api(path)
        fields = ("id", "tag_name", "target_commitish", "draft", "prerelease", "updated_at")
        check(all(current[k] == r[k] for k in fields), "Release changed during cleanup")
        inspect_release(current)
        guard(latest)
        gh("api", "--method", "DELETE", API + path)
        gh("api", "--method", "DELETE", API + "/git/refs/tags/" + current["tag_name"])
        removed += sum(a["size"] for a in current["assets"])
        print("Removed", current["tag_name"], flush=True)
    guard(latest)
    remaining = {r["id"] for r in published() if not r["draft"]}
    check(remaining == {r["id"] for r in keep}, "Unexpected retained releases")
    print("Kept", [r["tag_name"] for r in keep], "removed", len(old), "asset bytes", removed)


if __name__ == "__main__":
    run()
