#!/bin/bash
set -euo pipefail

VERSION="${1:-}"

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_DIR="$(dirname "$SCRIPT_DIR")"

if [[ -z "$VERSION" ]]; then
    echo "Usage: $0 <version-tag>   e.g. $0 v1.2.0" >&2
    exit 1
fi

semver='^v(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)(-[0-9A-Za-z.-]+)?(\+[0-9A-Za-z.-]+)?$'
if [[ ! "$VERSION" =~ $semver ]]; then
    echo "ERROR: '$VERSION' is not a valid semver tag (expected vMAJOR.MINOR.PATCH)" >&2
    exit 1
fi

if git rev-parse -q --verify "refs/tags/$VERSION" >/dev/null; then
    echo "ERROR: tag '$VERSION' already exists" >&2
    exit 1
fi

cd "$PROJECT_DIR"
BRANCH="$(git branch --show-current)"
if [[ -z "$BRANCH" ]]; then
    echo "ERROR: no branch is checked out, so the version bump could not be pushed" >&2
    exit 1
fi

# The AppImage is named after the version in pyproject.toml, and the app shows the one in
# __init__.py. The release workflow refuses a tag that does not match pyproject.toml.
VERSION_FILES=(pyproject.toml artifact_gui/__init__.py)
if ! git diff --quiet HEAD -- "${VERSION_FILES[@]}"; then
    echo "ERROR: commit or undo your changes to these files first: ${VERSION_FILES[*]}" >&2
    exit 1
fi
if ! grep -q '^version = ".*"$' pyproject.toml ||
    ! grep -q '^__version__ = ".*"$' artifact_gui/__init__.py; then
    echo "ERROR: no version found in one of these files: ${VERSION_FILES[*]}" >&2
    exit 1
fi

TMP_RELEASE_NOTES="/tmp/release_notes_$VERSION.md"
trap 'rm -f "$TMP_RELEASE_NOTES"' EXIT

cp release_template.md "$TMP_RELEASE_NOTES"
code --wait "$TMP_RELEASE_NOTES"
echo "Done editing"
if ! grep -q '[^[:space:]]' "$TMP_RELEASE_NOTES"; then
    echo "ERROR: the release notes are empty, so nothing was changed" >&2
    exit 1
fi

APP_VERSION="${VERSION#v}"
OLD_VERSION="$(sed -n 's/^__version__ = "\(.*\)"$/\1/p' artifact_gui/__init__.py)"
sed -i "s/^version = \".*\"$/version = \"$APP_VERSION\"/" pyproject.toml
sed -i "s/^__version__ = \".*\"$/__version__ = \"$APP_VERSION\"/" artifact_gui/__init__.py
if ! git diff --quiet -- "${VERSION_FILES[@]}"; then
    # Only these files, even if something else is staged
    git commit -m "Bump version" -m "$OLD_VERSION -> $APP_VERSION" -- "${VERSION_FILES[@]}"
fi

# --cleanup=whitespace stops git from stripping '#' lines as comments, which
# would otherwise delete every markdown '## heading' from the release notes.
git tag -a --cleanup=whitespace "$VERSION" -F "$TMP_RELEASE_NOTES"
read -rn 1 -p "Tag ready, push $BRANCH and $VERSION now? (y/n) " push
echo
if [[ "$push" == "y" ]]; then
    # Either both or neither, since the tag starts the release
    git push --atomic origin "$BRANCH" "$VERSION"
else
    echo "Not pushing. You'll have to manually do"
    echo "git push --atomic origin $BRANCH $VERSION"
fi
