"""The scripts that bootstrap.py runs on hosts.

Both check everything they can before they change anything, and report a problem as
a line that starts with ``majakka:``. Success ends with ``majakka-done``.
"""

# POSIX sh, as root. Set before it: name, admin, install_sudo, take_over, public_key.
# stdin: possibly an unused sudo password, then "majakka-password:<password>".
LINUX_SCRIPT = r"""
set -eu
umask 077
PATH=/usr/sbin:/usr/bin:/sbin:/bin:/usr/local/sbin:/usr/local/bin
export PATH
stop() { echo "majakka: $1" >&2; exit 3; }
have() { command -v "$1" >/dev/null 2>&1; }

password=
while IFS= read -r line; do
  case $line in majakka-password:*) password=${line#majakka-password:}; break ;; esac
done
[ -n "$password" ] || stop "The new password did not arrive."

[ "$(id -u)" -eq 0 ] || stop "The administrator does not get root access."
have chpasswd || stop "chpasswd is not installed."
have useradd || have adduser || stop "Neither useradd nor adduser is installed."
sudoers=/etc/sudoers.d/majakka-$name
if [ -n "$admin" ] && ! have sudo; then
  [ -n "$install_sudo" ] ||
    stop "sudo is not installed. Allow Majakka to install it, or install it yourself."
  have apt-get || stop "sudo is not installed, and Majakka can only install it with apt."
fi

exists=
if uid=$(id -u "$name" 2>/dev/null); then
  exists=1
  [ -n "$take_over" ] || stop "There is already an account $name."
  # 65534 and around it: nobody.
  [ "$uid" -ge 1000 ] && [ "$uid" -lt 65000 ] ||
    stop "$name is a system account. Choose another name."
fi

if [ -n "$admin" ]; then
  if ! have sudo; then
    export DEBIAN_FRONTEND=noninteractive
    # One source that does not answer is no problem if another has sudo.
    apt-get -qq update </dev/null >&2 || true
    apt-get -qq -y -o DPkg::Lock::Timeout=20 install --no-install-recommends sudo \
      </dev/null >&2 || stop "sudo could not be installed."
  fi
  { have visudo && [ -d /etc/sudoers.d ]; } || stop "sudo has no visudo or /etc/sudoers.d."
fi

if [ -z "$exists" ]; then
  shell=/bin/sh
  [ ! -x /bin/bash ] || shell=/bin/bash
  if have useradd; then
    useradd -m -s "$shell" -c "Majakka service account" "$name" >&2
  else
    adduser -D -s "$shell" -g "Majakka service account" "$name" >&2
  fi
fi
printf '%s:%s\n' "$name" "$password" | chpasswd >&2

# As the account itself: its home directory may hold links that root must not follow.
printf '%s\n' "$public_key" | su -s /bin/sh "$name" -c '
  set -eu
  umask 077
  cd
  mkdir -p .ssh
  chmod 700 .ssh
  touch .ssh/authorized_keys
  { grep -v " majakka-service-account\$" .ssh/authorized_keys || true; cat; } > .ssh/majakka.new
  mv .ssh/majakka.new .ssh/authorized_keys
  if command -v restorecon >/dev/null 2>&1; then restorecon -R .ssh || true; fi
' >&2

if [ -n "$admin" ]; then
  # sudo ignores names with a dot, so the file has no effect before it is checked.
  new=$sudoers.new
  {
    # openSUSE asks for the password of root by default.
    if grep -rqs targetpw /etc/sudoers /etc/sudoers.d /usr/etc/sudoers; then
      echo "Defaults:$name !targetpw"
    fi
    echo "$name ALL=(ALL:ALL) ALL"
  } > "$new"
  if ! visudo -cf "$new" >/dev/null; then
    rm -f "$new"
    stop "sudo does not accept the rule for $name."
  fi
  chmod 440 "$new"
  mv "$new" "$sudoers"
else
  rm -f "$sudoers"
fi
echo majakka-done
"""

# PowerShell 5.1, as an administrator.
WINDOWS_SCRIPT = r"""
param([string]$Name, [securestring]$Password, [bool]$Administrator, [bool]$TakeOver)
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
try {
    $me = [Security.Principal.WindowsIdentity]::GetCurrent()
    $admins = New-Object Security.Principal.SecurityIdentifier 'S-1-5-32-544'
    if (-not (New-Object Security.Principal.WindowsPrincipal $me).IsInRole($admins)) {
        throw 'The temporary login does not have administrator rights over WinRM.'
    }
    if ((Get-CimInstance Win32_ComputerSystem).DomainRole -ge 4) {
        throw 'This is a domain controller, which has no local accounts. Create a domain account and enter it on the host.'
    }
    if ($Administrator) {
        # Otherwise Windows takes the rights away when a local administrator signs in remotely.
        $key = 'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Policies\System'
        $policy = Get-ItemProperty $key
        if ($policy.EnableLUA -ne 0 -and $policy.LocalAccountTokenFilterPolicy -ne 1) {
            throw 'Windows limits the rights of local administrators that sign in remotely. To allow them, set LocalAccountTokenFilterPolicy to 1 (DWORD) in HKLM\SOFTWARE\Microsoft\Windows\CurrentVersion\Policies\System, or run winrm quickconfig on the machine.'
        }
    }

    $user = Get-LocalUser | Where-Object Name -eq $Name
    if ($user) {
        if (-not $TakeOver) { throw "There is already an account $Name." }
        if ($user.SID.Value -eq $me.User.Value -or $user.SID.Value -match '-50[0-4]$') {
            throw "$Name is the temporary login or a built-in account. Choose another name."
        }
        Set-LocalUser -Name $Name -Password $Password -PasswordNeverExpires $true -AccountNeverExpires
        Enable-LocalUser -Name $Name
    } else {
        New-LocalUser -Name $Name -Password $Password -PasswordNeverExpires -AccountNeverExpires `
            -Description 'Majakka service account' | Out-Null
    }

    # Groups by SID: their names are translated. Remote Management Users may use WinRM.
    try { Add-LocalGroupMember -SID 'S-1-5-32-580' -Member $Name }
    catch [Microsoft.PowerShell.Commands.MemberExistsException] { }
    if ($Administrator) {
        try { Add-LocalGroupMember -SID 'S-1-5-32-544' -Member $Name }
        catch [Microsoft.PowerShell.Commands.MemberExistsException] { }
    } else {
        try { Remove-LocalGroupMember -SID 'S-1-5-32-544' -Member $Name }
        catch [Microsoft.PowerShell.Commands.MemberNotFoundException] { }
    }
    "majakka-done:$env:COMPUTERNAME"
} catch {
    "majakka: $($_.Exception.Message)"
}
"""  # noqa: E501

# Let an account of the domain sign in over WinRM ($Step 'remote'), take that back ('undo'), or make
# it an administrator ('administrator'). Changes nothing in the domain itself.
WINDOWS_DOMAIN_SCRIPT = r"""
param([string]$Step, [string]$Account, [string]$Domain)
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
try {
    $me = [Security.Principal.WindowsIdentity]::GetCurrent()
    $admins = New-Object Security.Principal.SecurityIdentifier 'S-1-5-32-544'
    if (-not (New-Object Security.Principal.WindowsPrincipal $me).IsInRole($admins)) {
        throw 'The temporary login does not have administrator rights over WinRM.'
    }
    $machine = Get-CimInstance Win32_ComputerSystem
    if (-not $machine.PartOfDomain) { throw 'This machine is not in a domain.' }
    if ($machine.DomainRole -ge 4) {
        throw 'This is a domain controller, which has no local groups. Give the account its rights in Active Directory, and leave the temporary login empty.'
    }
    if ($Domain -and $machine.Domain -ne $Domain) {
        throw "This machine is in the domain $($machine.Domain), and the account was saved for $Domain."
    }
    try {
        $sid = (New-Object Security.Principal.NTAccount $Account).Translate([Security.Principal.SecurityIdentifier])
        $name = $sid.Translate([Security.Principal.NTAccount]).Value
    } catch { throw "Windows cannot find the account $Account. Check its name and domain." }
    if ($name -notlike '*\*' -or $name.Split('\')[0] -in $env:COMPUTERNAME, 'BUILTIN', 'NT AUTHORITY') {
        throw "$name is not a domain account."
    }

    # Groups by SID: their names are translated. Remote Management Users may use WinRM.
    $changed = 'no'
    if ($Step -eq 'undo') {
        Remove-LocalGroupMember -SID 'S-1-5-32-580' -Member $sid.Value
    } else {
        $group = if ($Step -eq 'administrator') { 'S-1-5-32-544' } else { 'S-1-5-32-580' }
        try { Add-LocalGroupMember -SID $group -Member $sid.Value; $changed = 'yes' }
        catch [Microsoft.PowerShell.Commands.MemberExistsException] { }
    }
    "majakka-done:${changed}:$name"
} catch {
    "majakka: $($_.Exception.Message)"
}
"""  # noqa: E501

WINDOWS_CHECK = r"""
$me = New-Object Security.Principal.WindowsPrincipal ([Security.Principal.WindowsIdentity]::GetCurrent())
"$($me.IsInRole((New-Object Security.Principal.SecurityIdentifier 'S-1-5-32-544')))"
"""  # noqa: E501
