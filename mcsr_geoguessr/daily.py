import sys

from .app import create_app
from .geoguessr import ImportError as RankingsError


def main():
    try:
        app = create_app()
        if not app.config["GEOGUESSR_COOKIE_CONFIGURED"]:
            print("Daily challenge skipped. The GeoGuessr cookie is not configured.")
            return 0
        print(app.extensions["update_daily"]())
    except RankingsError as error:
        print(f"Daily challenge failed. {error}", file=sys.stderr)
        return 1
    except Exception:
        print("Daily challenge failed. Check the database and application configuration.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
