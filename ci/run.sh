#!/bin/bash
# All automated tests. The same script runs in the Vagrant VM (run_unittests_in_vagrant.sh)
# and on GitHub (.github/workflows/unittest.yml). See README_Vagrant.md.
#
# usage: ci/run.sh [SECTION...]     (default: all sections)
#   static     undefined names (pyflakes), types in kassenbuch.py (mypy), shell scripts
#   unit       unit tests and doctests, with the GUI files compiled
#   output     regression test: complete output of kassenbuch.py as saved in fixtures/expected
#   purchases  purchases in the real GUI with FAUCard emulator and dummy printer
#   kiosk      the kiosk session (nodm) starts the GUI; only where it is installed (Vagrant)
#   interna    cron jobs of the private repository FabLabKasse-interna, if available
#
# environment:
#   INTERNA         path of FabLabKasse-interna (default: the copy in the Vagrant VM, or
#                   next to this repository)
#   ALLOWED_SKIPS   if set: a skipped test counts as failure, unless its line matches this
#                   regular expression. Used on GitHub, so that tests don't silently vanish.
#
# Needs a system set up by install_debian.sh (after an update: vagrant provision).
# Results: test-results/summary.txt, logs and screenshots in the same directory.
# Exit code 1 if anything failed.

set -u
cd "$(dirname "$(readlink -f "$0")")/.." || exit 1
RESULTS=$PWD/test-results
INTERNA_UPLOAD=/tmp/FabLabKasse-interna-upload
SECTIONS=${*:-static unit output purchases kiosk interna}

for s in $SECTIONS; do
    case $s in
        static | unit | output | purchases | kiosk | interna) ;;
        *) echo "unknown section: $s" >&2; sed -n '5,11p' "$0" >&2; exit 2 ;;
    esac
done
for c in pyflakes3 mypy shellcheck faketime socat; do
    if ! command -v $c > /dev/null; then
        echo "$c is missing, please run install_debian.sh again (Vagrant: vagrant provision)" >&2
        exit 1
    fi
done
rm -rf "$RESULTS"
mkdir -p "$RESULTS"

result() { # result NAME DETAIL OUTPUT_FILE COMMAND...: PASS if the command succeeds
    local name=$1 detail=$2 out=$3
    shift 3
    if "$@" > "$out" 2>&1; then
        echo "PASS: $name${detail:+ | $detail}"
    else
        cat "$out"
        echo "FAIL: $name | see ${out#"$PWD"/}"
        return 1
    fi
}

undefined_names() {
    # pxss.py is a library that uses "from ctypes import *"
    ! find . -name "*.py" -not -path "./.*" -not -path "*/uic_generated/*" \
        -not -path "*/magpos/*" -not -path "*/pxss/*" -print0 \
        | xargs -0 pyflakes3 | grep -E "undefined|invalid syntax|SyntaxError|IndentationError"
}

shell_scripts() {
    find . -name "*.sh" -not -path "./.*" -not -path "*/magpos/*" -print0 \
        | xargs -0 shellcheck --severity=error
}

static() {
    local status=0
    result "static: no undefined names" "" "$RESULTS/pyflakes.txt" undefined_names || status=1
    result "static: types in kassenbuch.py (mypy)" "" "$RESULTS/mypy.txt" \
        mypy --ignore-missing-imports --follow-imports=silent --cache-dir=/dev/null \
        FabLabKasse/kassenbuch.py || status=1
    result "static: shell scripts (shellcheck)" "" "$RESULTS/shellcheck.txt" \
        shell_scripts || status=1
    return $status
}

compile_ui() { (cd FabLabKasse/UI && ./compile_all.py); }

unit() {
    local status=0 out=$RESULTS/unittests.txt skipped
    export QT_QPA_PLATFORM=offscreen
    result "unit: GUI files compile" "" "$RESULTS/compile_ui.txt" compile_ui || status=1
    # config.ini is needed by some tests; an existing one is not changed
    [ -f FabLabKasse/config.ini ] || cp FabLabKasse/config.ini.example FabLabKasse/config.ini
    if python3 -m unittest discover -v > "$out" 2>&1; then
        echo "PASS: unit: unit tests | $(grep -E '^Ran ' "$out")"
    else
        cat "$out"
        echo "FAIL: unit: unit tests | $(tail -1 "$out")"
        status=1
    fi
    skipped=$(grep -E "\.\.\. skipped" "$out" | cut -d' ' -f1 | tr '\n' ' ')
    [ -z "$skipped" ] || echo "SKIP: unit: skipped unit tests | $skipped"
    result "unit: doctests of kassenbuch.py" "" "$RESULTS/doctest.txt" \
        python3 -m doctest FabLabKasse/kassenbuch.py || status=1
    return $status
}

output() { python3 ci/check_output.py; }

purchases() { python3 ci/check_purchases.py "$RESULTS"; }

kiosk() {
    if [ -d /home/vagrant ] && command -v nodm > /dev/null; then
        bash ci/check_kiosk.sh "$RESULTS"
    else
        echo "SKIP: kiosk: GUI in the kiosk session | only in the Vagrant VM"
    fi
}

interna() {
    # vagrant upload puts the directory either at the given path or below it, depending on
    # the Vagrant version
    local d dir="" status
    for d in ${INTERNA:+"$INTERNA"} "$INTERNA_UPLOAD/FabLabKasse-interna" "$INTERNA_UPLOAD" \
        ../FabLabKasse-interna; do
        if [ -f "$d/ci/run.sh" ]; then
            dir=$d
            break
        fi
    done
    if [ -z "$dir" ]; then
        echo "SKIP: interna: cron jobs of FabLabKasse-interna | repository not available"
        return 0
    fi
    bash "$dir/ci/run.sh" "$PWD" "$RESULTS"
    status=$?
    # the copy in the VM contains the production config.ini, don't leave it there
    rm -rf "$INTERNA_UPLOAD"
    return $status
}

status=0
for s in $SECTIONS; do
    echo
    echo "=== $s"
    $s 2>&1 | tee "$RESULTS/$s.log"
    [ "${PIPESTATUS[0]}" = 0 ] || status=1
    # a section that ends without any result must not count as success
    if ! grep -q -E "^(PASS|FAIL|SKIP): " "$RESULTS/$s.log"; then
        echo "FAIL: $s: no results" | tee -a "$RESULTS/$s.log"
        status=1
    fi
done

lines() { for s in $SECTIONS; do grep -h -E "^(PASS|FAIL|SKIP): " "$RESULTS/$s.log"; done; }
if [ -n "${ALLOWED_SKIPS:-}" ] && lines | grep "^SKIP: " | grep -q -v -E "$ALLOWED_SKIPS"; then
    unexpected=1
    status=1
fi
{
    echo "Results of $(date '+%F %T'), details in test-results/"
    echo
    lines
    [ -z "${unexpected:-}" ] || echo "FAIL: tests were skipped that must run here"
    echo
    if [ $status = 0 ]; then echo "Overall: PASS"; else echo "Overall: FAIL"; fi
} > "$RESULTS/summary.txt"
echo
echo "=== summary"
cat "$RESULTS/summary.txt"
exit $status
