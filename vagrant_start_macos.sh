#!/bin/bash
# Start the Vagrant VM on macOS and run all tests in it. See README_Vagrant.md.
#
# usage: ./vagrant_start_macos.sh [--headless] [--no-tests] [--unit-only]
#   --headless   no VM window; only has an effect when the VM is started, not if it is
#                already running
#   --no-tests   only start (and on the first run: install) the VM
#   --unit-only  only the unit tests, not the checks in vagrant_checks/
#
# Only for Macs with an Intel processor: the VM (Vagrant box ubuntu/jammy64) is an x86 VM,
# which VirtualBox cannot run on Apple Silicon (M1 and later).
#
# The first run downloads the Ubuntu box and installs everything in the VM, which takes a
# while. Afterwards the VM is reused.
#
# Written for the bash 3.2 that comes with macOS.

set -u
cd "$(dirname "$0")" || exit 1

HEADLESS=0
TESTS=all
for arg in "$@"; do
    case $arg in
        --headless) HEADLESS=1 ;;
        --no-tests) TESTS=none ;;
        --unit-only) TESTS=unit ;;
        *) echo "unknown option: $arg" >&2; sed -n '3,8p' "$0" >&2; exit 2 ;;
    esac
done

if [ "$(uname -m)" = "arm64" ]; then
    echo "This Mac has an Apple Silicon processor. VirtualBox can only run ARM VMs there," >&2
    echo "but the Vagrant box ubuntu/jammy64 is an x86 VM, so the Vagrant VM does not work" >&2
    echo "on this Mac. Please use a Linux or Windows PC, or a Mac with an Intel processor." >&2
    exit 1
fi

problem=0
if ! command -v vagrant > /dev/null; then
    echo "Vagrant is not installed: 'brew install --cask vagrant'" >&2
    echo "  or https://developer.hashicorp.com/vagrant/install#darwin" >&2
    problem=1
fi
if ! command -v VBoxManage > /dev/null; then
    echo "VirtualBox is not installed: 'brew install --cask virtualbox'" >&2
    echo "  or https://www.virtualbox.org/wiki/Downloads" >&2
    problem=1
fi
[ $problem = 0 ] || exit 1

# optional FAUCard plugin (private repository): fetch it if you have access
MAGPOS=FabLabKasse/faucardPayment/magpos
if [ ! -d "$MAGPOS" ]; then
    if GIT_TERMINAL_PROMPT=0 GIT_SSH_COMMAND="ssh -o BatchMode=yes" git clone -q \
        -c core.autocrlf=false git@github.com:fau-fablab/FablabKasse_MagnaCarta.git \
        "$MAGPOS" 2> /dev/null; then
        echo "FAUCard plugin downloaded to $MAGPOS"
    else
        echo "Note: FAUCard plugin not available (no access to FablabKasse_MagnaCarta)," \
            "testing without it."
    fi
fi
if [ ! -d ../FabLabKasse-interna ]; then
    echo "Note: ../FabLabKasse-interna not found, its checks are skipped."
fi

if [ $HEADLESS = 1 ]; then
    export FABLABKASSE_VAGRANT_HEADLESS=1
fi

case $TESTS in
    none)
        vagrant up && vagrant rsync
        status=$?
        echo
        echo "VM is running. Start the GUI with ./run_in_vagrant.sh, get a shell with 'vagrant ssh'."
        exit $status
        ;;
    unit) ./run_unittests_in_vagrant.sh --unit-only ;;
    all) ./run_unittests_in_vagrant.sh ;;
esac
status=$?
echo
[ $TESTS = all ] && echo "Results: vagrant-test-results/summary.txt"
exit $status
