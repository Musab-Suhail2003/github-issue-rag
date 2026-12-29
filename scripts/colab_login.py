"""One-time Colab sign-in, stored as a GitHub secret for the workflows.

    python scripts/colab_login.py     # needs google-colab-cli==0.8.1 and gh

The credential goes straight to GitHub: never printed, never written to disk.
Undo: gh secret delete COLAB_TOKEN, then remove "Google Cloud SDK" (the name
this sign-in uses) at https://myaccount.google.com/connections
"""
from __future__ import annotations

import json
import subprocess
import sys
from importlib import resources

from colab_cli import auth
from colab_cli.client import Client, ColabRequestError, Prod
from google.auth.transport.requests import AuthorizedSession

SECRET = "COLAB_TOKEN"

# The tool's default also asks for Google Cloud and Drive access. We need neither,
# so a leaked token could start Colab sessions but not read any files.
SCOPES = [
    "openid",
    "https://www.googleapis.com/auth/userinfo.email",
    "https://www.googleapis.com/auth/colaboratory",
]


def main() -> None:
    auth.PUBLIC_SCOPES = SCOPES
    config = json.loads(resources.files("colab_cli").joinpath("oauth_config.json").read_text())
    creds = auth._run_remote_flow(config)
    if not creds.refresh_token:
        sys.exit("Google returned no refresh token, so nothing was saved. Try again.")

    # Google shows each permission as its own checkbox, so one can be left off.
    granted = creds.scopes or []
    granted = granted.split() if isinstance(granted, str) else list(granted)
    missing = [x for x in SCOPES if x not in granted]
    if missing:
        sys.exit("Nothing was saved: these permissions were not ticked on Google's page:\n  "
                 + "\n  ".join(missing) + "\nRun this again and tick every box.")

    # Catch a sign-in Colab rejects now, not later in a workflow.
    try:
        sessions = Client(Prod(), AuthorizedSession(creds)).list_assignments()
    except ColabRequestError as e:
        sys.exit(f"Nothing was saved: all permissions were granted, but Colab refused.\n  {e}")
    print(f"Colab accepted the sign-in ({len(sessions)} session(s) running).")

    subprocess.run(["gh", "secret", "set", SECRET], input=creds.to_json(), text=True, check=True)
    print(f"Saved as the GitHub secret {SECRET}.")


if __name__ == "__main__":
    main()
