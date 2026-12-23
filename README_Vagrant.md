# Testing in a VM

- Install vagrant and virtualbox
- run `vagrant up`, wait a long time
- you now have a VirtualBox Ubuntu VM with the software running. The git repository is accessible from inside the VM as /home/vagrant/FabLabKasse.

Use `vagrant rsync` to sync the files from outside the VM into the VM. This is also automatically called by `vagrant up` (under certain conditions - once per VM boot?).

Use `vagrant ssh` to get a shell inside the VM. From there you can:

- `cat .xsession_errors` to see the output of the running kassenterminal instance
- `export DISPLAY=:0`, then you can run X applications like xterm
- `sudo service nodm restart` to restart the graphical session and FabLabKasse application

`run_in_vagrant.sh` will automate most of these steps for you. It runs `rsync` and then the GUI with dummy printserver and (if available) FAUCard emulator.


When changing `install_debian.sh`, don't forget to:

- `vagrant rsync` to sync your changes and then
- `vagrant provision` to run the modified code


# Automated tests in the VM

One command starts the VM (on the first run: downloads and installs it) and runs all tests in it:

| System | Command |
|---|---|
| Linux | `./vagrant_start_linux.sh` |
| macOS (Intel only) | `./vagrant_start_macos.sh` |
| Windows (PowerShell) | `powershell -ExecutionPolicy Bypass -File .\vagrant_start_windows.ps1` |

Options (Windows: `-Headless`, `-NoTests`, `-UnitOnly`):

- `--headless`: no VM window, for machines without a desktop. Only has an effect when the VM is started, not if it is already running.
- `--no-tests`: only start the VM, e.g. for manual testing.
- `--unit-only`: only the unit tests.

The scripts check that Vagrant and VirtualBox are installed, point out known conflicts (KVM on Linux, Hyper-V on Windows), fetch the FAUCard plugin if you have access to the private repository `FablabKasse_MagnaCarta`, and then call `run_unittests_in_vagrant.sh`. That script can also be called directly, as before.

The tests are:

1. the unit tests (`python3 -m unittest discover`), unchanged
2. `vagrant_checks/check_gui.sh`: the kiosk session starts the GUI with dummy printer and FAUCard emulator, without tracebacks; screenshot in `gui.png`
3. `vagrant_checks/check_faucard.py`: payments against the FAUCard emulator: successful payment, balance too low, card removed during the deduction and then cancelled. Skipped without the FAUCard plugin.
4. the checks of the private repository FabLabKasse-interna (cron jobs, mails, backups), if it is checked out next to this repository as `../FabLabKasse-interna`. They don't send anything: mail, scp, ssh etc. are replaced by stand-ins in the VM.

The results are in `vagrant-test-results/` (`summary.txt` and one log per check), via the shared folder. If your setup syncs with rsync instead, they stay in the VM; the summary is also printed at the end of the output. The exit code is 0 only if everything passed.

The tests don't change the GUI session for manual use: they restart it, as `run_in_vagrant.sh` does, and work in temporary directories that are removed afterwards.

What the tests can't check in Vagrant, and why, is listed in `unit_test_omitted_in_vagrant.txt`.
