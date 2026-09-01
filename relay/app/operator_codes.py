import argparse

from .code_store import OperatorEmailProvider
from .main import email_provider, normalize_email


def main():
    parser = argparse.ArgumentParser(
        description="Retrieve one internal-test verification code once",
    )
    parser.add_argument("email")
    args = parser.parse_args()
    if not isinstance(email_provider, OperatorEmailProvider):
        raise SystemExit("operator email mode is not enabled")
    code = email_provider.take(normalize_email(args.email))
    if not code:
        raise SystemExit("no pending verification code")
    print(code)


if __name__ == "__main__":
    main()
