#!/usr/bin/env python3
"""Fingerprint current changed source, including new files, across checkpoints."""
import hashlib
import os
import stat
import subprocess
import sys


def fingerprint(root, base):
    def git(*args):
        return subprocess.check_output(["git", "-C", root, *args])

    # Compare the actual working tree against the pinned base. Newly created
    # files matter before they are staged; the union is invariant when a
    # trusted checkpoint commits those same files.
    paths = set(git("diff", "--no-ext-diff", "--no-renames", "--name-only",
                    "-z", base, "--").split(b"\0"))
    paths.update(git("ls-files", "--others", "--exclude-standard", "-z").split(b"\0"))
    paths.discard(b"")
    digest = hashlib.sha256()
    for path in sorted(paths):
        absolute = os.path.join(os.fsencode(root), path)
        digest.update(len(path).to_bytes(8, "big") + path)
        try:
            mode = os.lstat(absolute).st_mode
        except FileNotFoundError:
            digest.update(b"deleted\0")
            continue
        if stat.S_ISLNK(mode):
            target = os.readlink(absolute)
            digest.update(b"symlink\0" + hashlib.sha256(target).digest())
        elif stat.S_ISREG(mode):
            digest.update(b"executable\0" if mode & stat.S_IXUSR else b"file\0")
            content = hashlib.sha256()
            with open(absolute, "rb") as source:
                for chunk in iter(lambda: source.read(1024 * 1024), b""):
                    content.update(chunk)
            digest.update(content.digest())
        else:
            # Unsupported changed filesystem entries cannot be silently
            # interpreted as unchanged evidence.
            raise ValueError("Unsupported changed source entry")
    return digest.hexdigest()


if __name__ == "__main__":
    try:
        print(fingerprint(sys.argv[1], sys.argv[2]))
    except (OSError, ValueError, subprocess.SubprocessError):
        print("Unable to fingerprint diagnostic source evidence", file=sys.stderr)
        sys.exit(1)
