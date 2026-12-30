"""Check the interpreter before importing FastLog or installing packages."""

import sys


def check(version, warn=True):
    # Keep this script runnable on older Python 3 versions.
    current = tuple(version[:2])
    if current < (3, 11):
        print(
            "Python {}.{} 版本过低。请使用 Python 3.11 或 3.12 重新创建 .venv。".format(
                *current
            ),
            file=sys.stderr,
        )
        return 1
    if warn and current > (3, 12):
        print(
            "Python {}.{} 尚未验证，将继续启动。建议使用 3.11 或 3.12。".format(
                *current
            ),
            file=sys.stderr,
        )
    return 0


if __name__ == "__main__":
    if hasattr(sys.stderr, "reconfigure") and not sys.stderr.isatty():
        sys.stderr.reconfigure(encoding="utf-8", errors="backslashreplace")
    sys.exit(check(sys.version_info, warn="--minimum-only" not in sys.argv))
