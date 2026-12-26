# Start the Vagrant VM on Windows and run all tests in it. See README_Vagrant.md.
#
# usage (in PowerShell, in this directory):
#   powershell -ExecutionPolicy Bypass -File .\vagrant_start_windows.ps1 [-Headless] [-NoTests] [-UnitOnly]
#     -Headless   no VM window; only has an effect when the VM is started, not if it is
#                 already running
#     -NoTests    only start (and on the first run: install) the VM
#     -UnitOnly   only the unit tests, not the checks in vagrant_checks\
#
# The first run downloads the Ubuntu box and installs everything in the VM, which takes a
# while. Afterwards the VM is reused.
#
# Windows has no sh, so this script runs the steps of run_unittests_in_vagrant.sh itself.
# Please keep both in sync.

param(
    [switch]$Headless,
    [switch]$NoTests,
    [switch]$UnitOnly
)

Set-Location -Path $PSScriptRoot

$problem = $false
if (-not (Get-Command vagrant -ErrorAction SilentlyContinue)) {
    Write-Host "Vagrant is not installed: https://developer.hashicorp.com/vagrant/install#windows"
    $problem = $true
}
$vboxmanage = Join-Path $env:ProgramFiles "Oracle\VirtualBox\VBoxManage.exe"
if (-not ((Get-Command VBoxManage -ErrorAction SilentlyContinue) -or (Test-Path $vboxmanage))) {
    Write-Host "VirtualBox is not installed: https://www.virtualbox.org/wiki/Downloads"
    $problem = $true
}
if ($problem) { exit 1 }

# VirtualBox is slow or fails to start VMs while Hyper-V (also WSL 2, Windows Sandbox) is on
try {
    if ((Get-CimInstance -ClassName Win32_ComputerSystem).HypervisorPresent) {
        Write-Host "Note: Hyper-V is active (e.g. for WSL 2). If VirtualBox fails to start the VM or is"
        Write-Host "      very slow, see https://www.virtualbox.org/manual/topics/hyperv.html"
    }
} catch {}

# The scripts run in the Linux VM and need Unix line endings. .gitattributes ensures this
# for new checkouts; older checkouts with core.autocrlf=true may still have Windows ones.
$scriptText = [System.IO.File]::ReadAllText((Join-Path $PSScriptRoot "install_debian.sh"))
if ($scriptText.Contains("`r`n")) {
    Write-Host "The shell scripts in this checkout have Windows line endings and will fail in the VM."
    Write-Host "Commit or stash your changes, then run in this directory:"
    Write-Host "    git rm -r -q --cached ."
    Write-Host "    git reset -q --hard"
    exit 1
}

# optional FAUCard plugin (private repository): fetch it if you have access
$magpos = "FabLabKasse\faucardPayment\magpos"
if (-not (Test-Path $magpos)) {
    $env:GIT_TERMINAL_PROMPT = "0"
    $env:GIT_SSH_COMMAND = "ssh -o BatchMode=yes"
    git clone -q -c core.autocrlf=false git@github.com:fau-fablab/FablabKasse_MagnaCarta.git $magpos 2>$null
    if ($LASTEXITCODE -eq 0) {
        Write-Host "FAUCard plugin downloaded to $magpos"
    } else {
        Write-Host "Note: FAUCard plugin not available (no access to FablabKasse_MagnaCarta), testing without it."
    }
    Remove-Item Env:GIT_TERMINAL_PROMPT, Env:GIT_SSH_COMMAND
}
$interna = Join-Path (Split-Path $PSScriptRoot -Parent) "FabLabKasse-interna"
$withInterna = Test-Path (Join-Path $interna "vagrant_checks\run.sh")
if (-not (Test-Path $interna)) {
    Write-Host "Note: ..\FabLabKasse-interna not found, its checks are skipped."
}

# set only for this script: a PowerShell window started with .\vagrant_start_windows.ps1
# keeps its environment, and a later manual 'vagrant up' would otherwise be headless too
$oldHeadless = $env:FABLABKASSE_VAGRANT_HEADLESS
if ($Headless) { $env:FABLABKASSE_VAGRANT_HEADLESS = "1" }
try {
    # --- from here on the same steps as run_unittests_in_vagrant.sh ---

    # ensure VM is up and up-to-date
    vagrant up
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
    vagrant rsync
    if ($NoTests) {
        Write-Host ""
        Write-Host "VM is running. Get a shell with 'vagrant ssh'. To start the GUI as run_in_vagrant.sh does,"
        Write-Host "see README_Vagrant.md."
        exit 0
    }

    # FabLabKasse-interna (optional): copy it into the VM for its checks
    if ($withInterna -and -not $UnitOnly) {
        Write-Host "Copying ..\FabLabKasse-interna into the VM for its checks"
        vagrant ssh -c "rm -rf /tmp/FabLabKasse-interna-upload"
        vagrant upload $interna /tmp/FabLabKasse-interna-upload
    }

    # restart session
    vagrant ssh -c "sudo service nodm restart"

    # run all unittest cases in all .py files inside FabLabKasse
    vagrant ssh -c "cd FabLabKasse && python3 -m unittest discover -v"
    $unittests = $LASTEXITCODE
    if ($UnitOnly) { exit $unittests }

    # checks that the unit tests don't cover
    vagrant ssh -c "/home/vagrant/FabLabKasse/vagrant_checks/run_checks.sh $unittests"
    $status = $LASTEXITCODE
    Write-Host ""
    Write-Host "Results: vagrant-test-results\summary.txt"
    exit $status
} finally {
    $env:FABLABKASSE_VAGRANT_HEADLESS = $oldHeadless
}
