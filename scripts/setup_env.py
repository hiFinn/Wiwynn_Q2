"""Generate local credentials without overwriting an existing configuration."""
from pathlib import Path
import secrets


def main():
    root = Path(__file__).resolve().parents[1]
    target = root / ".env"
    if target.exists():
        raise SystemExit(".env already exists; no changes made.")
    replacements = {
        "replace-with-random-database-password": secrets.token_hex(24),
        "replace-with-random-root-password": secrets.token_hex(24),
        "replace-with-a-random-secret-at-least-32-characters": secrets.token_hex(32),
        "replace-with-random-admin-password": secrets.token_urlsafe(18),
        "replace-with-random-user-password": secrets.token_urlsafe(18),
        "replace-with-random-viewer-password": secrets.token_urlsafe(18),
    }
    content = (root / ".env.example").read_text(encoding="utf-8")
    for placeholder, value in replacements.items():
        content = content.replace(placeholder, value)
    # Exclusive creation avoids overwriting credentials in a concurrent invocation.
    with target.open("x", encoding="utf-8", newline="\n") as handle:
        handle.write(content)
    try:
        target.chmod(0o600)
    except OSError:
        pass
    print("Created .env with random credentials. Account usernames: admin / user / viewer.")
    print("Read ADMIN_PASSWORD, DEMO_USER_PASSWORD, DEMO_VIEWER_PASSWORD from .env locally.")


if __name__ == "__main__":
    main()
