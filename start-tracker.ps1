# Records ranks from this PC until the GitHub version is live.
# The key is typed into this window, kept in memory only, and never saved.
$ErrorActionPreference = "Continue"
Set-Location -LiteralPath $PSScriptRoot
$Host.UI.RawUI.WindowTitle = "LoL Climb tracker - leave open"
Write-Host "LoL Climb tracker. Leave this window open." -ForegroundColor Cyan
Write-Host "Paste your Riot API key and press Enter. It stays hidden and is not saved."
$secure = Read-Host "Riot API key" -AsSecureString
$ptr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secure)
$env:RIOT_API_KEY = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($ptr).Trim()
[Runtime.InteropServices.Marshal]::ZeroFreeBSTR($ptr)
$python = "python"
if (-not (Get-Command python -ErrorAction SilentlyContinue)) { $python = "py" }
while ($true) {
    & $python tracker.py
    $code = $LASTEXITCODE
    Write-Host ""
    if ($code -ne 0) {
        Write-Host "Update FAILED. If it says the key is invalid or expired, close this window and start again with a new key." -ForegroundColor Red
    } else {
        $data = Get-Content -LiteralPath "site\data.json" -Raw -Encoding UTF8 | ConvertFrom-Json
        Write-Host ("Saved at " + (Get-Date -Format "h:mm tt") + ". Phase: " + $data.phase) -ForegroundColor Green
        foreach ($p in $data.players) {
            $rank = "Unranked"
            if ($p.current_rank) { $rank = $p.current_rank.display }
            if ($p.update_error) {
                Write-Host ("  " + $p.riot_id + ": " + $p.update_error) -ForegroundColor Yellow
            } else {
                Write-Host ("  " + $p.riot_id + ": " + $rank)
            }
        }
    }
    Write-Host "Next update in 5 minutes."
    Start-Sleep -Seconds 300
}
