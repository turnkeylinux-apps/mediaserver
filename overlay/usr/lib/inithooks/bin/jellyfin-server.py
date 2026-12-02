#!/usr/bin/python3
"""Set the Jellyfin administrator password during first boot."""

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.request


BASE_URL = "http://127.0.0.1:8096"
STATE_DIR = "/var/lib/inithooks/jellyfin"
BOOTSTRAP_PASSWORD_FILE = STATE_DIR + "/image-password"
RETAINED_PASSWORD_FILE = STATE_DIR + "/current-password"
NEXT_PASSWORD_FILE = STATE_DIR + "/next-password"
HANDOFF_FILE = STATE_DIR + "/password-handoff"
HANDOFF_READY_FILE = STATE_DIR + "/handoff-ready"
COMPLETE_FILE = STATE_DIR + "/setup-complete"
AUTHORIZATION = (
    'MediaBrowser Client="TurnKey Linux", Device="First boot", '
    'DeviceId="turnkey-firstboot", Version="19"'
)


def api_request(path, payload=None, token=None):
    data = None if payload is None else json.dumps(payload).encode("utf-8")
    authorization = AUTHORIZATION
    if token:
        authorization += f', Token="{token}"'
    headers = {
        "Accept": "application/json",
        "Authorization": authorization,
    }
    if payload is not None:
        headers["Content-Type"] = "application/json"

    request = urllib.request.Request(
        BASE_URL + path,
        data=data,
        headers=headers,
        method="POST" if payload is not None else "GET",
    )
    with urllib.request.urlopen(request, timeout=30) as response:
        body = response.read()
    return json.loads(body) if body else None


def prompt_password():
    try:
        from libinithooks.dialog_wrapper import Dialog
    except ImportError as error:
        raise RuntimeError(
            "a password must be supplied with --pass or --pass-stdin"
        ) from error

    dialog = Dialog("TurnKey Linux - First boot configuration")
    return dialog.get_password(
        "Jellyfin Password",
        "Enter a new password for the Jellyfin administrator account.",
    )


def main():
    parser = argparse.ArgumentParser()
    password_source = parser.add_mutually_exclusive_group()
    password_source.add_argument("-p", "--pass", dest="password")
    password_source.add_argument("--pass-stdin", action="store_true")
    parser.add_argument("--keep-bootstrap", action="store_true")
    args = parser.parse_args()
    if args.pass_stdin:
        password = sys.stdin.read()
    elif args.password is not None:
        password = args.password
    else:
        password = prompt_password()
    if not password:
        raise RuntimeError("the Jellyfin administrator password cannot be empty")

    candidates = []
    for path in (RETAINED_PASSWORD_FILE, BOOTSTRAP_PASSWORD_FILE, NEXT_PASSWORD_FILE):
        try:
            with open(path, encoding="utf-8") as password_file:
                candidates.append((path, password_file.read().rstrip("\n")))
        except FileNotFoundError:
            continue
    if not candidates:
        raise RuntimeError("the Jellyfin bootstrap credential is missing; use Jellyfin password recovery")

    try:
        # Try the staged credential after an interrupted password change.
        authentication = None
        for path, bootstrap_password in candidates:
            for attempt in range(6):
                try:
                    authentication = api_request(
                        "/Users/AuthenticateByName",
                        {"Username": "jellyfin", "Pw": bootstrap_password},
                    )
                    break
                except urllib.error.HTTPError as error:
                    if error.code == 401:
                        error.close()
                        break
                    if error.code != 503 or attempt == 5:
                        raise
                    error.close()
                    time.sleep(5)
            if authentication:
                break
        token = authentication.get("AccessToken") if authentication else None
        if not isinstance(token, str) or not token:
            raise RuntimeError("Jellyfin rejected the stored setup credential")

        # If a previous change succeeded before interruption, preserve that
        # working credential before staging a different replacement.
        if path == NEXT_PASSWORD_FILE:
            os.replace(NEXT_PASSWORD_FILE, RETAINED_PASSWORD_FILE)
        fd = os.open(NEXT_PASSWORD_FILE, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as staged:
            os.fchmod(staged.fileno(), 0o600)
            staged.write(password)
            staged.flush()
            os.fsync(staged.fileno())

        api_request(
            "/Users/Password",
            {
                "CurrentPw": bootstrap_password,
                "NewPw": password,
                "ResetPassword": False,
            },
            token,
        )
    except urllib.error.HTTPError as error:
        detail = error.read().decode("utf-8", errors="replace").strip()
        message = f"Jellyfin returned HTTP {error.code}"
        if detail:
            message += f": {detail}"
        raise RuntimeError(message) from error
    except urllib.error.URLError as error:
        raise RuntimeError(f"cannot reach Jellyfin: {error.reason}") from error

    if args.keep_bootstrap:
        os.replace(NEXT_PASSWORD_FILE, RETAINED_PASSWORD_FILE)
        try:
            os.unlink(BOOTSTRAP_PASSWORD_FILE)
        except FileNotFoundError:
            pass
        fd = os.open(HANDOFF_READY_FILE, os.O_CREAT | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
        os.close(fd)
    else:
        fd = os.open(COMPLETE_FILE, os.O_CREAT | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
        os.close(fd)
        for path in (BOOTSTRAP_PASSWORD_FILE, RETAINED_PASSWORD_FILE, NEXT_PASSWORD_FILE, HANDOFF_FILE, HANDOFF_READY_FILE):
            try:
                os.unlink(path)
            except FileNotFoundError:
                pass


if __name__ == "__main__":
    try:
        main()
    except RuntimeError as error:
        print(f"error: {error}", file=sys.stderr)
        sys.exit(1)
