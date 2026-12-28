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

# How it works:
# 1. Every section is a shell function of the same name. The main loop at the end calls them
#    one after the other; a failure does not stop the remaining sections.
# 2. Every test prints one line that starts with "PASS: ", "FAIL: " or "SKIP: ", in the form
#    "PASS: section: name | detail". The scripts called from here do the same.
# 3. The output of each section is shown and saved as test-results/SECTION.log. The summary
#    is made from the PASS/FAIL/SKIP lines in these logs.
# 4. The run fails if a section returns something other than 0, or if any log contains a
#    FAIL line. A new test should still do both: print FAIL and return an error.
#
# To add a section: write a function, then add its name to the usage text above, to the
# default of SECTIONS and to the check of the arguments.

# -------------------------------------------------------------------------------- settings
# -u: using an unset variable is an error, which finds typing mistakes. Not -e: the script has
# to continue after a failed test, so every exit code is handled explicitly.
set -u
# Change to the top directory of the repository, wherever the script was called from. All
# paths below are relative to it.
cd "$(dirname "$(readlink -f "$0")")/.." || exit 1
RESULTS=$PWD/test-results
# run_unittests_in_vagrant.sh copies FabLabKasse-interna to this place in the VM
INTERNA_UPLOAD=/tmp/FabLabKasse-interna-upload
# The sections given as arguments, or all of them
SECTIONS=${*:-static unit output purchases kiosk interna}

# ----------------------------------------------------------------- checks before the start
# Refuse unknown section names, because the main loop runs each name as a command. The sed
# command prints the list of sections from the top of this file (lines 5 to 11: adjust the
# numbers if the lines move).
for s in $SECTIONS; do
    case $s in
        static | unit | output | purchases | kiosk | interna) ;;
        *) echo "unknown section: $s" >&2; sed -n '5,11p' "$0" >&2; exit 2 ;;
    esac
done
# Stop early with a hint if the VM was set up by an older install_debian.sh. Otherwise the
# tests would fail later with messages that are hard to understand.
for c in pyflakes3 mypy shellcheck faketime socat; do
    if ! command -v $c > /dev/null; then
        echo "$c is missing, please run install_debian.sh again (Vagrant: vagrant provision)" >&2
        exit 1
    fi
done
# Start with an empty directory, so that no old results are mixed in
rm -rf "$RESULTS"
mkdir -p "$RESULTS"

# ---------------------------------------------------------------------------------- helper
# Runs a command as one test. Its output goes to OUTPUT_FILE and is only shown if the command
# fails, which keeps the log short. DETAIL is optional ("" for none) and shown after PASS.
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

# ------------------------------------------------------------------------- section: static
# Checks that don't run the program.
#
# undefined_names succeeds if pyflakes finds no undefined names and no syntax errors. Its other
# messages (such as unused imports) are ignored: grep selects the serious ones, and the "!"
# turns "grep found something" into a failure. "2>&1" is needed because pyflakes reports
# syntax errors on its error output, which grep would not see otherwise.
# Left out: hidden directories, generated GUI files and the private FAUCard plugin (magpos).
undefined_names() {
    # pxss.py is a library that uses "from ctypes import *"
    ! find . -name "*.py" -not -path "./.*" -not -path "*/uic_generated/*" \
        -not -path "*/magpos/*" -not -path "*/pxss/*" -print0 \
        | xargs -0 pyflakes3 2>&1 | grep -E "undefined|invalid syntax|SyntaxError|IndentationError"
}

# Only real errors (--severity=error), no warnings or style advice
shell_scripts() {
    find . -name "*.sh" -not -path "./.*" -not -path "*/magpos/*" -print0 \
        | xargs -0 shellcheck --severity=error
}

static() {
    local status=0
    # "|| status=1" remembers a failure and continues, so that one run shows all problems
    result "static: no undefined names" "" "$RESULTS/pyflakes.txt" undefined_names || status=1
    # --ignore-missing-imports: libraries without type information are no error
    # --follow-imports=silent:  report errors in kassenbuch.py only, not in imported modules
    # --cache-dir=/dev/null:    leave no .mypy_cache in the repository
    result "static: types in kassenbuch.py (mypy)" "" "$RESULTS/mypy.txt" \
        mypy --ignore-missing-imports --follow-imports=silent --cache-dir=/dev/null \
        FabLabKasse/kassenbuch.py || status=1
    result "static: shell scripts (shellcheck)" "" "$RESULTS/shellcheck.txt" \
        shell_scripts || status=1
    return $status
}

# --------------------------------------------------------------------------- section: unit
# compile_all.py has to run in its own directory. The outer parentheses start a subshell, so
# that the "cd" does not affect the rest of this script.
compile_ui() { (cd FabLabKasse/UI && ./compile_all.py); }

unit() {
    local status=0 out=$RESULTS/unittests.txt skipped
    # Qt draws into memory, so no screen is needed
    export QT_QPA_PLATFORM=offscreen
    # Python modules are generated from the .ui files. Without them, the tests that import
    # the GUI would be skipped.
    result "unit: GUI files compile" "" "$RESULTS/compile_ui.txt" compile_ui || status=1
    # config.ini is needed by some tests; an existing one is not changed
    [ -f FabLabKasse/config.ini ] || cp FabLabKasse/config.ini.example FabLabKasse/config.ini
    # Not done with result(), because the PASS line shows the number of tests ("Ran 47 tests").
    # -v prints one line per test, which is needed to find the skipped ones below.
    if python3 -m unittest discover -v > "$out" 2>&1; then
        echo "PASS: unit: unit tests | $(grep -E '^Ran ' "$out")"
    else
        cat "$out"
        echo "FAIL: unit: unit tests | $(tail -1 "$out")"
        status=1
    fi
    # unittest counts skipped tests as success. Report them as SKIP, so that they are visible
    # and ALLOWED_SKIPS applies to them.
    skipped=$(grep -E "\.\.\. skipped" "$out" | cut -d' ' -f1 | tr '\n' ' ')
    [ -z "$skipped" ] || echo "SKIP: unit: skipped unit tests | $skipped"
    # The examples in the docstrings of kassenbuch.py
    result "unit: doctests of kassenbuch.py" "" "$RESULTS/doctest.txt" \
        python3 -m doctest FabLabKasse/kassenbuch.py || status=1
    return $status
}

# ------------------------------------------------------------------------- section: output
# Compares the output of kassenbuch.py with ci/fixtures/expected/. After an intended change of
# the output: run "ci/check_output.py --update" and review the changes with "git diff".
output() { python3 ci/check_output.py; }

# ---------------------------------------------------------------------- section: purchases
# Operates the real GUI with mouse clicks (ci/gui_driver.py) and checks the database, stored
# tax, receipt and card balance after each purchase. Uses made-up data in a temporary copy of
# the repository. The FAUCard purchases are skipped if the private plugin is not installed.
purchases() { python3 ci/check_purchases.py "$RESULTS"; }

# -------------------------------------------------------------------------- section: kiosk
# Restarts the graphical session, therefore only in the VM: it is recognized by the home
# directory of the user "vagrant" and by nodm, which logs in automatically and starts the GUI.
kiosk() {
    if [ -d /home/vagrant ] && command -v nodm > /dev/null; then
        bash ci/check_kiosk.sh "$RESULTS"
    else
        echo "SKIP: kiosk: GUI in the kiosk session | only in the Vagrant VM"
    fi
}

# ------------------------------------------------------------------------ section: interna
# Finds FabLabKasse-interna and starts the tests that are stored there. Nothing is sent: they
# replace mail, scp, ssh etc. by stand-ins that only record.
interna() {
    # vagrant upload puts the directory either at the given path or below it, depending on
    # the Vagrant version
    local d dir="" status
    # The first directory that contains ci/run.sh is used. ${INTERNA:+"$INTERNA"} adds
    # nothing to the list if INTERNA is not set.
    for d in ${INTERNA:+"$INTERNA"} "$INTERNA_UPLOAD/FabLabKasse-interna" "$INTERNA_UPLOAD" \
        ../FabLabKasse-interna; do
        if [ -f "$d/ci/run.sh" ]; then
            dir=$d
            break
        fi
    done
    # Not an error: most developers don't have access to the private repository
    if [ -z "$dir" ]; then
        echo "SKIP: interna: cron jobs of FabLabKasse-interna | repository not available"
        return 0
    fi
    # Arguments: the FabLabKasse to be tested, and where to store the results
    bash "$dir/ci/run.sh" "$PWD" "$RESULTS"
    status=$?
    # the copy in the VM contains the production config.ini, don't leave it there
    rm -rf "$INTERNA_UPLOAD"
    return $status
}

# ------------------------------------------------------------------------------- main loop
# status becomes 1 as soon as anything fails, and is the exit code of this script
status=0
for s in $SECTIONS; do
    echo
    echo "=== $s"
    # Call the function named like the section; tee shows the output and saves it. As part of a
    # pipe the function runs in a subshell, so its variables and exports (such as
    # QT_QPA_PLATFORM) don't affect other sections.
    $s 2>&1 | tee "$RESULTS/$s.log"
    # $? would be the exit code of tee. PIPESTATUS[0] is the one of the section.
    [ "${PIPESTATUS[0]}" = 0 ] || status=1
    # a section that ends without any result must not count as success
    if ! grep -q -E "^(PASS|FAIL|SKIP): " "$RESULTS/$s.log"; then
        echo "FAIL: $s: no results" | tee -a "$RESULTS/$s.log"
        status=1
    fi
done

# --------------------------------------------------------------------------------- summary
# All result lines, in the order of the sections
lines() { for s in $SECTIONS; do grep -h -E "^(PASS|FAIL|SKIP): " "$RESULTS/$s.log"; done; }
# A FAIL line always fails the run, even if the section forgot to return an error code
if lines | grep -q "^FAIL: "; then status=1; fi
# Is there a SKIP line that does not match ALLOWED_SKIPS? (grep -v: lines that don't match)
if [ -n "${ALLOWED_SKIPS:-}" ] && lines | grep "^SKIP: " | grep -q -v -E "$ALLOWED_SKIPS"; then
    unexpected=1
    status=1
fi
# The braces group the commands, so that their whole output goes to summary.txt. They don't
# start a subshell.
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
# 0 if everything passed. GitHub shows the check as failed otherwise.
exit $status
