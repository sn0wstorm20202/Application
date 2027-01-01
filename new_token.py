"""Get today's INDmoney access token with the authenticator code and save it in .env.

Asks for the MPIN and the 6-digit code in this window. Neither is saved or shown, and the
token is never shown. Each run makes one attempt only, because INDmoney locks after 5 wrong codes.
"""

import getpass
import json
import os
import re
import sys
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

ENV_FILE = Path(__file__).resolve().parent / ".env"
URL = "https://api.indmoney.com/generate/token"
IST = timezone(timedelta(hours=5, minutes=30))


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None  # a redirect could carry the MPIN to another site


def read_value(name, path):
    value = ""
    if path.exists():
        for line in path.read_text(encoding="utf-8-sig").splitlines():
            key, _, rest = line.partition("=")
            if key.strip() == name:
                value = rest.strip().strip("\"'")
    return value


def save_value(name, value, path):
    """Set one line of .env and keep every other line."""
    lines = path.read_text(encoding="utf-8-sig").splitlines() if path.exists() else []
    lines = [line for line in lines if line.partition("=")[0].strip() != name]
    part = path.with_name(".env.part")
    try:
        part.write_text("\n".join([*lines, f"{name}={value}"]) + "\n", encoding="utf-8")
        os.replace(part, path)
    finally:
        part.unlink(missing_ok=True)


def request_token(client_id, mpin, code, url=URL):
    """The new token and its end time. Raises RuntimeError with a plain message."""
    request = urllib.request.Request(
        url,
        data=json.dumps({"mpin": mpin, "totp": code}).encode(),
        headers={"x-api-key": client_id, "Content-Type": "application/json",
                 "Accept": "application/json", "User-Agent": "ipo-screener/1.0"},
        method="POST",
    )
    try:
        with urllib.request.build_opener(_NoRedirect).open(request, timeout=30) as reply:
            answer = json.loads(reply.read(100_000))
    except urllib.error.HTTPError as error:
        try:
            message = str(json.loads(error.read(100_000))["message"])[:200]
        except (ValueError, KeyError, TypeError, OSError):
            message = "no reason given"
        raise RuntimeError(f"INDmoney said no (HTTP {error.code}): {message}") from None
    except (OSError, ValueError):
        raise RuntimeError("INDmoney could not be reached or gave an unreadable answer.") from None
    token = answer.get("token") if isinstance(answer, dict) else None
    if not isinstance(token, str) or not re.fullmatch(r"[\x21-\x7e]{20,}", token):
        raise RuntimeError("INDmoney's answer held no usable token.")
    try:
        ends = datetime.fromtimestamp(answer["expires_in"], IST).strftime("%d %b %Y %H:%M IST")
    except (KeyError, TypeError, ValueError, OverflowError, OSError):
        ends = "07:00 IST"
    return token, ends


def main(path=ENV_FILE, url=URL, ask=input, ask_hidden=getpass.getpass):
    client_id = read_value("INDSTOCKS_CLIENT_ID", path)
    if not client_id:
        print("No client ID. Add a line INDSTOCKS_CLIENT_ID=your-client-id to .env")
        return 1
    print("New INDmoney token for the IPO screener\n")
    mpin = ask_hidden("INDmoney MPIN (nothing shows while you type), then Enter: ").strip()
    code = ask("6-digit code from your authenticator app, then Enter: ").replace(" ", "")
    if not re.fullmatch(r"[0-9]{4,8}", mpin) or not re.fullmatch(r"[0-9]{6}", code):
        print("\nNothing was sent: the MPIN must be digits and the code must be 6 digits.")
        return 1
    try:
        token, ends = request_token(client_id, mpin, code, url)
        save_value("INDSTOCKS_TOKEN", token, path)
    except RuntimeError as error:
        print(f"\nNOT DONE. {error}\nYour old .env is unchanged.")
        return 1
    except OSError:
        print("\nNOT DONE. The token was created but .env could not be written. "
              "Close it in your editor, wait a minute and try again.")
        return 1
    print(f"\nDONE. The token is saved and works until {ends}.\n"
          "The app picks it up by itself within about a minute.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
