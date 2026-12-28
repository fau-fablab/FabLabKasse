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

If the VM was installed before `ci/run.sh` existed, run `vagrant rsync && vagrant provision` once.

## What is tested

`ci/run.sh` runs all tests. The same script runs on GitHub for every pull request, so there is only one test suite. Single sections: `vagrant ssh -c "FabLabKasse/ci/run.sh purchases"`.

| Section | Content | Vagrant | GitHub | GitHub, interna |
|---|---|---|---|---|
| `static` | undefined names, types in `kassenbuch.py` (mypy), shell scripts | yes | yes | yes |
| `unit` | unit tests, doctests | yes | yes | yes |
| `output` | regression test: complete output of `kassenbuch.py` compared with `ci/fixtures/expected/` | yes | yes | yes |
| `purchases` | purchases in the real GUI, see below | yes | without FAUCard | yes, with a key for the plugin |
| `kiosk` | the kiosk session starts the GUI, screenshot | yes | no | no |
| `interna` | cron jobs, mails and backups of the private repository FabLabKasse-interna, if checked out next to this one. Nothing is sent. | yes | no | yes |

The code style (black) is checked by a separate workflow on GitHub.

**Purchases** (`ci/check_purchases.py`): a script clicks through the GUI like a user, chooses several articles (one costs fractions of a cent), pays, and then checks the database, `kassenbuch.py show` and `export`, and what the receipt printer got:

- FAUCard: normal, cancelled early, cancelled too late, card removed, balance too low
- cash: exact amount, a few cents too much
- client accounts: account 1 (tax tag `fablab`), FAU-internal (`intern`), without tag
- change of the tax rate in `config.ini`: old invoices stay the same, new ones use it

They use a temporary copy of the program with a made-up product list and database, and don't need a display. A single purchase: `ci/check_purchases.py /tmp/results "cash, exact"`.

**Intended changes of the output:** if `output` fails because you changed the output on purpose, run `ci/check_output.py --update` in the VM and commit the changed files in `ci/fixtures/expected/`.

## Results

The results are in `test-results/` (`summary.txt`, one log per section, screenshots; for failed purchases also the logs and the database), via the shared folder. If your setup syncs with rsync instead, they stay in the VM; the summary is also printed at the end of the output. On GitHub, they are attached to the run as `test-results`. The exit code is 0 only if everything passed. Skipped tests are listed as SKIP with the reason; on GitHub, an unexpected skip is a failure.

What the tests can't check in Vagrant, and why, is listed in `unit_test_omitted_in_vagrant.txt`.
