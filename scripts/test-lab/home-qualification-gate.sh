#!/bin/sh
# Check the four explicit results from this attempt before running qualification.
if [ "$#" -lt 6 ] || [ "$5" != "--" ]; then
    printf '%s\n' 'usage: home-qualification-gate.sh resources lifecycle transports preflight -- command [args...]' >&2
    exit 2
fi
for result in "$1" "$2" "$3" "$4"; do
    if [ ! -f "$result" ] || [ -L "$result" ] || ! status=$(cat -- "$result") || [ "$status" != "0" ]; then
        printf '%s\n' "qualification blocked: $result" >&2
        exit 1
    fi
done
shift 5
exec "$@"
