"""Publish only the Windows installer and its checksum. Never execute staged bytes."""
from pathlib import Path
import hashlib
import json
import os
import re
import subprocess
import tempfile
import time

REPO = "Dangergrow/ONTEK-Labs-Releases"
API = "repos/" + REPO


def check(ok, what):
    if not ok:
        raise ValueError(what)


def gh(*args):
    return subprocess.check_output(["gh", *args])


def api(path):
    return json.loads(gh("api", API + path))


def version(tag):
    check(re.fullmatch(r"v(?:0|[1-9][0-9]{0,4})(?:\.(?:0|[1-9][0-9]{0,4})){3}", tag), "Bad tag")
    parts = tuple(map(int, tag[1:].split(".")))
    check(max(parts) <= 65535, "Invalid Windows version")
    return parts


def validate(m):
    version("v" + m["version"])
    check(type(m["publishLatest"]) is bool and m["channel"] in {"release-candidate", "stable"}, "Check channel")
    check(m["publishLatest"] or m["channel"] == "release-candidate", "Only candidates can use preview")
    check(re.fullmatch("[a-f0-9]{64}", m["sha256"]), "Bad checksum")
    check(0 < m["size"] <= 2**30 and 1 <= len(m["parts"]) <= 512, "Bad size")
    for p in m["parts"]:
        check(re.fullmatch("[a-f0-9]{40}", p["sha"]) and 0 < p["size"] <= 100_000_000, "Bad part")
    check(sum(p["size"] for p in m["parts"]) == m["size"], "Bad total")
    check(m["notes"].strip(), "Missing notes")
    if "promoteFrom" in m:
        check(m["publishLatest"] and re.fullmatch("[a-f0-9]{40}", m["promoteFrom"]), "Bad preview source")


def assemble(m, exe):
    digest = hashlib.sha256()
    with exe.open("xb") as out:
        for p in m["parts"]:
            data = gh("api", "-H", "Accept: application/vnd.github.raw+json", API + "/git/blobs/" + p["sha"])
            check(len(data) == p["size"], "Bad part size")
            digest.update(data)
            out.write(data)
    check(digest.hexdigest() == m["sha256"], "Installer SHA-256 mismatch")


def verify_assets(release, tag, expected, draft, preview=False):
    check(release["tag_name"] == tag and release["draft"] is draft and release["prerelease"] is preview, "Wrong release")
    assets = release["assets"]
    check(len(assets) == len(expected) and {a["name"] for a in assets} == set(expected), "Wrong asset list")
    for a in assets:
        size, digest = expected[a["name"]]
        check(a["state"] == "uploaded" and a["size"] == size and a["digest"] == "sha256:" + digest, "Bad asset")


def retry(func):
    for delay in (2, 4, 8, 16, 30, 45):
        try:
            return func()
        except (ValueError, KeyError, subprocess.CalledProcessError):
            time.sleep(delay)
    return func()


def publish(m, folder):
    validate(m)
    tag = "v" + m["version"]
    sha = os.environ["GITHUB_SHA"]
    exe = folder / ("ONTEK-Labs-" + m["version"] + "-win-x64-Setup.exe")
    sums = folder / "SHA256SUMS.txt"
    assemble(m, exe)
    sums.write_bytes((m["sha256"] + "  " + exe.name + "\n").encode())
    expected = {exe.name: (m["size"], m["sha256"]),
                sums.name: (sums.stat().st_size, hashlib.sha256(sums.read_bytes()).hexdigest())}
    rc = m["channel"] == "release-candidate"
    title = "Ontek Labs " + m["version"] + (" — Release Candidate" if rc else "")
    notes = ("Тестовый выпуск (Release Candidate).\n\n" if rc else "") + m["notes"]
    check(api("/branches/main")["commit"]["sha"] == sha, "Superseded request")
    preview = not m["publishLatest"]
    prior = api("/releases/latest")["tag_name"] if preview else None
    releases = api("/releases?per_page=100")
    previous = next((r for r in releases if r["tag_name"] == tag), None)
    for r in releases:
        if not r["draft"] and not r["prerelease"] and r["tag_name"] != tag:
            check(version(r["tag_name"]) < version(tag), "Refuse downgrade")
    source = m.get("promoteFrom")
    if source:
        check(previous is not None and not previous["draft"] and previous["target_commitish"] == source,
              "Expected an existing published candidate from the specified commit")
        ref = api("/git/ref/tags/" + tag)["object"]
        check(ref["type"] == "commit" and ref["sha"] == source, "Candidate tag moved")
        path = "/releases/" + str(previous["id"])
        current = api(path)
        check(current["target_commitish"] == source, "Candidate changed")
        verify_assets(current, tag, expected, False, current["prerelease"])
        if current["prerelease"]:
            check(api("/branches/main")["commit"]["sha"] == sha, "Superseded request")
            latest = api("/releases/latest")
            check(version(latest["tag_name"]) < version(tag), "Refuse downgrade")
            # Promote the verified assets in place without moving the tag or uploading new files.
            gh("api", "--method", "PATCH", API + path, "-F", "prerelease=false",
               "-f", "make_latest=true", "-f", "name=" + title, "-f", "body=" + notes)
        else:
            check(current["body"] == notes and current["name"] == title, "Different published release")
    elif previous is None:
        gh("release", "create", tag, str(exe), str(sums), "-R", REPO, "--draft", "--target", sha,
           "--title", title, "--notes", notes)
        previous = next(r for r in api("/releases?per_page=100") if r["tag_name"] == tag)
    check(previous["target_commitish"] == (source or sha), "Version already used by another commit")
    if previous["draft"]:
        path = "/releases/" + str(previous["id"])
        retry(lambda: verify_assets(api(path), tag, expected, True))
        check(api("/branches/main")["commit"]["sha"] == sha, "Superseded request")
        gh("api", "--method", "PATCH", API + path, "-F", "draft=false", "-F", "prerelease=" + str(preview).lower(),
           "-f", "make_latest=" + str(not preview).lower())

    def public_check():
        latest = json.loads(subprocess.check_output(["curl", "-fsS", "--max-time", "25",
            "https://api.github.com/" + API + "/releases/latest"]))
        if preview:
            check(latest["tag_name"] == prior, "Unexpected stable release change")
            verify_assets(api("/releases/tags/" + tag), tag, expected, False, True)
        else:
            verify_assets(latest, tag, expected, False)

    retry(public_check)
    download = "https://github.com/" + REPO + "/releases/download/" + tag + "/" + exe.name
    copy = folder / "public-download"
    subprocess.run(["curl", "--proto", "=https", "-fsSL", "--max-time", "180", "--retry", "3",
                    "-o", str(copy), download], check=True)
    with copy.open("rb") as f:
        check(hashlib.file_digest(f, "sha256").hexdigest() == m["sha256"], "Bad public download")
    print("Verified public preview:" if preview else "Verified public latest:", tag, exe.name, m["size"], m["sha256"])


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as output:
        publish(json.loads(Path(".github/release.json").read_text(encoding="utf-8")), Path(output))
