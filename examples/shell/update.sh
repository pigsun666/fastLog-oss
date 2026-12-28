#!/bin/sh
# Copy next to an existing app.jar, under a dedicated, operator-owned directory.
# start.sh / stop.sh must return only after the new state has been reached.
set -eu
umask 077
cd -P "$(dirname "$0")"
live=./app.jar
incoming=./incoming/app.jar
lock=./.fastlog-update-lock
manual=0

fail() {
    echo "$1" >&2
    exit 1
}

[ "$#" -eq 0 ] || fail "This hook accepts no arguments."
[ -f "$live" ] && [ ! -L "$live" ] || fail "Expected an ordinary app.jar."
[ ! -L ./incoming ] && [ ! -L "$incoming" ] && [ -s "$incoming" ] &&
    [ -f "$incoming" ] || fail "Missing or invalid handoff."
[ ! "$live" -ef "$incoming" ] || fail "Online and incoming JARs must be distinct."
for hook in ./stop.sh ./start.sh ./status.sh; do
    [ ! -L "$hook" ] && [ -f "$hook" ] && [ -x "$hook" ] ||
        fail "Missing executable service hook."
done
mkdir "$lock" 2>/dev/null || fail "Lock present or directory not writable. Inspect before retrying."
cleanup() {
    if [ "$manual" -eq 0 ]; then
        rmdir "$lock"
    else
        echo "State uncertain. Inspect the application and lock before any further update." >&2
    fi
}
trap cleanup EXIT
trap 'exit 2' HUP INT TERM

stopped() {
    result=0
    ./status.sh || result=$?
    [ "$result" -eq 3 ]
}

./status.sh || fail "Verify the original service is running."
run=$(mktemp -d "./.fastlog-backup.XXXXXXXX")
echo "Backup directory: $run"
cp -p "$live" "$run/previous.jar"
cp -p "$live" "$run/candidate.jar"
cat "$incoming" > "$run/candidate.jar"
cmp -s "$run/candidate.jar" "$incoming" || fail "Candidate verification failed."
cmp -s "$run/previous.jar" "$live" || fail "Online file changed before stop."

manual=1
./stop.sh && stopped || fail "Stop was not confirmed. Online JAR left in place."
cmp -s "$run/previous.jar" "$live" || fail "Online file changed while stopping."
mv -f "$run/candidate.jar" "$live"
if ./start.sh && ./status.sh; then
    manual=0
    echo "Updated and running."
    exit 0
fi

echo "Startup failed. Attempting to restore previous.jar." >&2
if ! stopped; then
    ./status.sh && ./stop.sh && stopped || fail "Cannot confirm a safe stop for recovery."
fi
cp -p "$run/previous.jar" "$run/restore.jar"
cmp -s "$run/restore.jar" "$run/previous.jar" || fail "Recovery copy failed verification."
mv -f "$run/restore.jar" "$live"
./start.sh && ./status.sh || fail "Could not confirm recovery."
manual=0
fail "Original service restarted. Verify application health before retrying."
