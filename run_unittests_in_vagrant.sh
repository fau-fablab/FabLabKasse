#!/bin/sh

# usage: ./run_unittests_in_vagrant.sh [--unit-only]
#
# Runs all automated tests (ci/run.sh) in the Vagrant VM, or only the unit tests with
# --unit-only. If FabLabKasse-interna is checked out next to this repository, its tests are
# included. Results: test-results/summary.txt
# See README_Vagrant.md.

# ensure VM is up and up-to-date
# (note: 'vagrant provision' is not run automatically)
vagrant up
vagrant rsync

if [ "$1" = "--unit-only" ]; then
    vagrant ssh -c "FabLabKasse/ci/run.sh unit"
    exit
fi

# FabLabKasse-interna (optional): copy it into the VM for its tests
if [ -f ../FabLabKasse-interna/ci/run.sh ]; then
    echo "Copying ../FabLabKasse-interna into the VM for its tests"
    vagrant ssh -c "rm -rf /tmp/FabLabKasse-interna-upload"
    vagrant upload ../FabLabKasse-interna /tmp/FabLabKasse-interna-upload
fi
vagrant ssh -c "FabLabKasse/ci/run.sh"
