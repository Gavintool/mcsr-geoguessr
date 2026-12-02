# Repository instructions

Update the documentation in the same change whenever you change behavior, UI labels or navigation, setup, configuration, or deployment. Check existing examples and instructions for anything the change makes stale.

- Update [README.md](README.md) for player and organizer workflows, local setup, environment variables, and deployment instructions.
- Update [IMPLEMENTATION.md](IMPLEMENTATION.md) for routes, authorization, scoring, storage, and other implementation details.

## Push and deploy after verification

For every completed change, run the relevant tests and smoke checks. If they pass and no known regression remains, commit only the intended changes, push them to `origin/main`, and deploy that exact commit to the existing MCSR GeoGuessr Render service. Do this as part of the task unless the user asks you not to; do not leave a verified change only in the local checkout.

After pushing, check whether Render queued the commit. If it did, monitor that deploy instead of starting a duplicate. If no deploy is queued, confirm `main` still points to the verified commit, then trigger a standard deploy on the existing service. Wait for Render to mark the intended commit live, check `/health`, and smoke-test the affected flow where practical. Report the commit, verification, and deploy status separately. If checks fail or the push or deploy is blocked, report what failed rather than pushing unverified code or claiming it is live.
