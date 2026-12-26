#!/bin/bash
# Checks that the kiosk session starts the GUI, run inside the Vagrant VM.
#
# Like run_in_vagrant.sh: starts the dummy receipt printer and (if available) the FAUCard
# emulator, restarts the graphical session, then checks that the GUI is still running after
# a while and wrote no Python traceback to ~/.xsession-errors. Saves a screenshot.
#
# usage: check_kiosk.sh RESULTS_DIR
# Prints lines "PASS: name | detail" / "FAIL: ..." / "SKIP: ...", exit code 1 on failure.

set -u
RESULTS=$1
APP=/home/vagrant/FabLabKasse/FabLabKasse
LOG=/home/vagrant/.xsession-errors
WAIT=60
FAILED=0

pass() { echo "PASS: kiosk: $1${2:+ | $2}"; }
fail() { echo "FAIL: kiosk: $1${2:+ | $2}"; FAILED=1; }

# background helpers as in run_in_vagrant.sh, stopped again at the end
PIDS=""
cleanup() { for p in $PIDS; do pkill -INT -P "$p" 2>/dev/null; kill "$p" 2>/dev/null; done; }
trap cleanup EXIT
killall -q -9 dummy-printserver.py run_emulator.sh 2>/dev/null
"$APP/tools/dummy-printserver.py" > "$RESULTS/dummy-printserver.log" 2>&1 &
PIDS="$PIDS $!"
EMULATOR=$APP/faucardPayment/magpos/emulator/run_emulator.sh
if [ -x "$EMULATOR" ]; then
    "$EMULATOR" > "$RESULTS/faucard-emulator.log" 2>&1 &
    PIDS="$PIDS $!"
    emulator="with FAUCard emulator"
else
    emulator="without FAUCard emulator (plugin not installed)"
fi
sleep 1

# only look at what this session writes to the log
before=$(wc -l < "$LOG" 2>/dev/null || echo 0)
sudo service nodm restart
sleep $WAIT
after=$(wc -l < "$LOG" 2>/dev/null || echo 0)
if [ "$after" -lt "$before" ]; then before=0; fi  # the log was started anew
tail -n +"$((before + 1))" "$LOG" > "$RESULTS/xsession-errors.log" 2>/dev/null

if pgrep -f "FabLabKasse.gui" > /dev/null; then
    pass "GUI is running after ${WAIT}s" "$emulator"
else
    fail "GUI is running after ${WAIT}s" "$emulator, see xsession-errors.log"
fi
tracebacks=$(grep -c "Traceback" "$RESULTS/xsession-errors.log")
if [ "$tracebacks" = 0 ]; then
    pass "no Python tracebacks in .xsession-errors"
else
    fail "no Python tracebacks in .xsession-errors" "$tracebacks found, see xsession-errors.log"
fi

# screenshot of display :0 with Qt (already installed, no extra package needed)
if DISPLAY=:0 python3 - "$RESULTS/gui.png" <<'EOF' 2> "$RESULTS/screenshot.log"
import sys
from qtpy import QtWidgets
app = QtWidgets.QApplication(sys.argv[:1])
screen = app.primaryScreen()
ok = screen.grabWindow(0).save(sys.argv[1])
sys.exit(0 if ok else 1)
EOF
then
    pass "screenshot" "gui.png"
else
    fail "screenshot" "see screenshot.log"
fi
exit $FAILED
