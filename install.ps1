# Install crabx's release binary:
#   powershell -ExecutionPolicy Bypass -c "curl.exe --proto '=https' --tlsv1.2 -fsSL https://crabx.kixel.me/install.ps1 | Out-String | iex"
# Crates to install afterwards with `crabx install` are arguments, when a script block runs it:
#   & ([scriptblock]::Create((curl.exe --proto '=https' --tlsv1.2 -fsSL https://crabx.kixel.me/install.ps1 | Out-String))) CRATE...
# or, for the line above, space-separated in CRABX_INSTALL.
# CRABX_VERSION picks a version instead of the newest stable one on crates.io, and
# CRABX_INSTALL_DIR the directory instead of ~\.local\bin.
# A script block keeps its variables out of the session `iex` runs it in, and errors throw
# rather than exit, which would close that session.
# The empty param block gives iex its own $args, so it can't take the caller's, and adds no common
# parameters, which would consume an option-like argument such as -Verbose before it is checked.
param()
& {
	$ErrorActionPreference = 'Stop'
	$ProgressPreference = 'SilentlyContinue'
	# The crates to install: the arguments, then CRABX_INSTALL's words.
	$specs = @($args) + @($env:CRABX_INSTALL -split '\s+' | Where-Object { $_ })
	# crabx install checks each spec itself; this keeps one from becoming an option of crabx install,
	# or a quote from changing how Windows PowerShell 5.1 passes it.
	foreach ($spec in $specs) {
		if ("$spec" -cnotmatch '\A[A-Za-z][0-9A-Za-z_.@+-]*\z') { throw "crabx install: invalid crate '$spec'; expected CRATE or CRATE@VERSION" }
	}

	# Windows PowerShell 5.1 may not offer TLS 1.2 by default.
	[Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12

	# Saves a URL to a file, following up to five redirects and refusing any hop that is not HTTPS:
	# Windows PowerShell 5.1's WebClient and Invoke-WebRequest follow an HTTPS-to-HTTP redirect.
	function Get-Https([string]$uri, [string]$file) {
		for ($hop = 0; $hop -le 5; $hop++) {
			if (([Uri]$uri).Scheme -ne 'https') { throw "crabx install: refusing to fetch $uri over a non-HTTPS connection" }
			$request = [Net.HttpWebRequest]::Create($uri)
			$request.AllowAutoRedirect = $false
			$response = $request.GetResponse()
			try {
				$status = [int]$response.StatusCode
				if ($status -ge 300 -and $status -lt 400) {
					$location = $response.Headers['Location']
					if (-not $location) { throw "crabx install: $uri redirected with no Location" }
					$uri = [Uri]::new([Uri]$uri, $location).AbsoluteUri
					continue
				}
				$out = [IO.File]::Create($file)
				try { $response.GetResponseStream().CopyTo($out) } finally { $out.Dispose() }
				return
			} finally {
				$response.Dispose()
			}
		}
		throw "crabx install: too many redirects fetching $uri"
	}

	# The OS's architecture, not this process's: an x64 PowerShell on Arm reports x64.
	$arch = [System.Runtime.InteropServices.RuntimeInformation]::OSArchitecture
	$target = switch ("$arch") {
		'X64' { 'x86_64-pc-windows-msvc' }
		'Arm64' { 'aarch64-pc-windows-msvc' }
		default { throw "crabx install: no prebuilt crabx for '$arch'; install it with ``cargo install crabx``" }
	}

	$temp = Join-Path ([System.IO.Path]::GetTempPath()) ([System.IO.Path]::GetRandomFileName())
	New-Item -ItemType Directory $temp | Out-Null
	$installDir = $env:CRABX_INSTALL_DIR
	try {
		$version = $env:CRABX_VERSION
		if (-not $version) {
			# The highest version on crates.io that is neither yanked nor a prerelease.
			try {
				Get-Https 'https://index.crates.io/cr/ab/crabx' "$temp\index"
			} catch {
				throw "crabx install: cannot read crabx's versions from crates.io: $_"
			}
			$version = Get-Content "$temp\index" | Where-Object { $_ } | ForEach-Object { $_ | ConvertFrom-Json } |
				Where-Object { -not $_.yanked -and ($_.vers -replace '\+.*', '') -notmatch '-' } |
				Sort-Object { [version]($_.vers -replace '\+.*', '') } | Select-Object -Last 1 -ExpandProperty vers
			if (-not $version) { throw 'crabx install: crates.io has no stable crabx release' }
		}
		# SemVer 2.0.0: no leading zeros in numeric parts, no empty identifiers. \z, not $, which
		# would let a trailing newline through.
		$num = '(0|[1-9][0-9]*)'
		$pre = '(0|[1-9][0-9]*|[0-9]*[A-Za-z-][0-9A-Za-z-]*)'
		$build = '[0-9A-Za-z-]+'
		if ($version -notmatch "^$num\.$num\.$num(-$pre(\.$pre)*)?(\+$build(\.$build)*)?\z") { throw "crabx install: invalid version $version; expected MAJOR.MINOR.PATCH as SemVer 2.0.0 defines it" }

		# 0.2.0 is the first version with `crabx install`; before it, `crabx install CRATE` would run a crate.
		$old = [version]($version -replace '[-+].*', '') -lt [version]'0.2.0'
		if ($old -and $specs) { throw "crabx install: crabx $version cannot install crates; use 0.2.0 or later" }

		$dir = if ($installDir) { $installDir } else { Join-Path $HOME '.local\bin' }
		$provider = $null
		$dir = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($dir, [ref]$provider, [ref]$null)
		if ($provider.Name -ne 'FileSystem') { throw 'crabx install: CRABX_INSTALL_DIR must be a filesystem path' }
		$crabx = Join-Path $dir 'crabx.exe'
		$name = "crabx-$target-v$version"
		$url = "https://github.com/kixel-ai/crabx/releases/download/crabx-v$version/$name.tgz"
		Write-Host "crabx install: downloading crabx $version for $target"
		try {
			Get-Https $url "$temp\crabx.tgz"
		} catch {
			throw "crabx install: cannot download ${url}; crabx $version's binaries may not be released yet: $_"
		}
		# Windows 10 1803 and later ship bsdtar.
		tar -xzf "$temp\crabx.tgz" -C $temp "$name/crabx.exe"
		if ($LASTEXITCODE -ne 0) { throw "crabx install: cannot extract $name.tgz" }
		$extracted = Join-Path $temp "$name\crabx.exe"
		if ($old) {
			New-Item -ItemType Directory -Force $dir | Out-Null
			Move-Item -Force -LiteralPath $extracted -Destination $crabx
			Write-Host "crabx install: installed $crabx"
			# Keep registry entries such as %JAVA_HOME%\bin expandable. Setting a user variable
			# through .NET tells running programs, such as Explorer, that the environment changed.
			$key = [Microsoft.Win32.Registry]::CurrentUser.CreateSubKey('Environment')
			try {
				$path = $key.GetValue('Path', '', [Microsoft.Win32.RegistryValueOptions]::DoNotExpandEnvironmentNames)
				if (($path -split ';') -notcontains $dir) {
					$kind = if ($path) { $key.GetValueKind('Path') } else { [Microsoft.Win32.RegistryValueKind]::ExpandString }
					$key.SetValue('Path', ((@($path, $dir) | Where-Object { $_ }) -join ';'), $kind)
					[Environment]::SetEnvironmentVariable('CRABX_PATH_CHANGED', '1', 'User')
					[Environment]::SetEnvironmentVariable('CRABX_PATH_CHANGED', $null, 'User')
					Write-Host "crabx install: added $dir to your PATH; new terminals will find crabx"
				}
			} finally {
				$key.Close()
			}
		} else {
			# Native commands don't resolve PowerShell paths such as ~\bin.
			$env:CRABX_INSTALL_DIR = $dir
			& $extracted install
			if ($LASTEXITCODE -ne 0) { throw "crabx install: crabx install failed with exit code $LASTEXITCODE" }
		}
		if (($env:Path -split ';') -notcontains $dir) {
			$env:Path = (@($env:Path, $dir) | Where-Object { $_ }) -join ';'
		}

		# One crate at a time, as an older crabx that CRABX_VERSION can choose takes only one, stopping at the first failure.
		foreach ($spec in $specs) {
			Write-Host "crabx install: crabx install $spec"
			& $crabx install $spec
			if ($LASTEXITCODE -ne 0) { throw "crabx install: crabx install $spec failed with exit code $LASTEXITCODE" }
		}
	} finally {
		$env:CRABX_INSTALL_DIR = $installDir
		Remove-Item -Recurse -Force -LiteralPath $temp
	}
} @args
