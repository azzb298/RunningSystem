#!/usr/bin/env python3
"""Create this project's ignored development config without printing secrets."""
from pathlib import Path
import os
import secrets

root = Path(__file__).resolve().parent.parent
target = root / ".env"
if target.exists():
    print("Existing .env preserved.")
    raise SystemExit(0)
values = {key: secrets.token_hex(24) for key in (
    "POSTGRES_ADMIN_PASSWORD", "POSTGRES_DEV_PASSWORD", "POSTGRES_TEST_PASSWORD",
    "TOKEN_SIGNING_KEY",
)}
text = (root / ".env.example").read_text()
for key, value in values.items():
    text = text.replace(f"{key}=CHANGE_ME", f"{key}={value}")
text = text.replace("TOKEN_SIGNING_KEY=\n", f"TOKEN_SIGNING_KEY={values['TOKEN_SIGNING_KEY']}\n")
text = text.replace("running_dev:CHANGE_ME", f"running_dev:{values['POSTGRES_DEV_PASSWORD']}")
text = text.replace("running_test:CHANGE_ME", f"running_test:{values['POSTGRES_TEST_PASSWORD']}")
with open(target, "x", opener=lambda path, flags: os.open(path, flags, 0o600)) as file:
    file.write(text)
print("Created protected .env for this project. No credentials displayed.")
