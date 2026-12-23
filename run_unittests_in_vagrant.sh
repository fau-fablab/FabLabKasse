#!/bin/sh

# usage: ./run_unittests_in_vagrant.sh [--unit-only]
#
# Runs the unit tests in the Vagrant VM, then (unless --unit-only) the checks in
# vagrant_checks/: GUI start, FAUCard payments and, if FabLabKasse-interna is checked out
# next to this repository, its checks. Results: vagrant-test-results/summary.txt
# See README_Vagrant.md.

# ensure VM is up and up-to-date
# (note: 'vagrant provision' is not run automatically)
vagrant up
vagrant rsync

# FabLabKasse-interna (optional): copy it into the VM for its checks
if [ "$1" != "--unit-only" ] && [ -f ../FabLabKasse-interna/vagrant_checks/run.sh ]; then
    echo "Copying ../FabLabKasse-interna into the VM for its checks"
    vagrant ssh -c "rm -rf /tmp/FabLabKasse-interna-upload"
    vagrant upload ../FabLabKasse-interna /tmp/FabLabKasse-interna-upload
fi

# restart session
vagrant ssh -c "sudo service nodm restart"

# run all unittest cases in all .py files inside FabLabKasse
vagrant ssh -c "cd FabLabKasse && python3 -m unittest discover -v"
UNITTESTS=$?

if [ "$1" = "--unit-only" ]; then
    exit $UNITTESTS
fi

# checks that the unit tests don't cover
vagrant ssh -c "/home/vagrant/FabLabKasse/vagrant_checks/run_checks.sh $UNITTESTS"
