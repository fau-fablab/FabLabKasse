#!/bin/bash
# Checks in the Vagrant VM that the unit tests don't cover. Called by
# run_unittests_in_vagrant.sh after the unit tests, see README_Vagrant.md.
#
# - check_gui.sh: GUI start with dummy printer and FAUCard emulator, screenshot
# - check_faucard.py: FAUCard payments against the emulator (needs the MagnaCarta plugin)
# - the checks of FabLabKasse-interna, if run_unittests_in_vagrant.sh copied it into the VM
#   (it does so if FabLabKasse-interna is checked out next to FabLabKasse)
#
# Results go to vagrant-test-results/ in the repository, i.e. they are visible on the host.
#
# usage: run_checks.sh [UNITTEST_EXIT_CODE]
#   UNITTEST_EXIT_CODE: result of the unit tests, run before by run_unittests_in_vagrant.sh,
#   only for the summary
# Exit code 1 if a check (or the unit tests) failed.

set -u
HERE=$(dirname "$(readlink -f "$0")")
RESULTS=/home/vagrant/FabLabKasse/vagrant-test-results
INTERNA_UPLOAD=/tmp/FabLabKasse-interna-upload

rm -rf "$RESULTS"
mkdir -p "$RESULTS"

run() { # run NAME COMMAND...: output to the console and to RESULTS/NAME.log
    local name=$1
    shift
    echo
    echo "=== $name"
    "$@" 2>&1 | tee "$RESULTS/$name.log"
    return "${PIPESTATUS[0]}"
}

status=0
if [ $# -ge 1 ]; then
    if [ "$1" = 0 ]; then
        echo "PASS: unit tests | python3 -m unittest discover" > "$RESULTS/unittests.log"
    else
        echo "FAIL: unit tests | see the output above" > "$RESULTS/unittests.log"
        status=1
    fi
fi
run gui bash "$HERE/check_gui.sh" "$RESULTS" || status=1
run faucard python3 "$HERE/check_faucard.py" || status=1

# FabLabKasse-interna: vagrant upload puts the directory either at the given path or
# below it, depending on the Vagrant version
INTERNA=""
for d in "$INTERNA_UPLOAD/FabLabKasse-interna" "$INTERNA_UPLOAD"; do
    if [ -f "$d/vagrant_checks/run.sh" ]; then INTERNA=$d; break; fi
done
if [ -n "$INTERNA" ]; then
    run interna bash "$INTERNA/vagrant_checks/run.sh" "$RESULTS" || status=1
    # the copy contains the production config.ini, don't leave it in the VM
    rm -rf "$INTERNA_UPLOAD"
else
    echo "SKIP: FabLabKasse-interna checks | not checked out next to FabLabKasse" \
        | tee "$RESULTS/interna.log"
fi

# summary of all checks
{
    echo "Results of $(date '+%F %T'), details in vagrant-test-results/"
    echo
    grep -h -E "^(PASS|FAIL|SKIP): " "$RESULTS"/*.log
    echo
    if [ $status = 0 ]; then echo "Overall: PASS"; else echo "Overall: FAIL"; fi
} > "$RESULTS/summary.txt"
echo
echo "=== summary"
cat "$RESULTS/summary.txt"
exit $status
