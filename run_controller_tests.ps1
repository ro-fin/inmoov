$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot
$packages = Join-Path $PSScriptRoot '.runtime-packages'
if (Test-Path -LiteralPath $packages) { $env:PYTHONPATH = $packages }
$modules = @(
  'test_arm_desktop', 'test_behavior', 'test_calibrator_motion', 'test_mega_calibration',
  'test_mega_controller', 'test_mega_face_link', 'test_motion_player', 'test_parent_watch',
  'test_review_fixes', 'test_robot_hub', 'test_robot_registry', 'test_session_access',
  'test_three_boards', 'test_twin_server', 'test_voice', 'test_voice_bridge'
)
$failures = @()
foreach ($module in $modules) {
  Write-Host "Running $module"
  & python -m unittest $module -q
  if ($LASTEXITCODE -ne 0) { $failures += $module }
}
if ($failures.Count) {
  Write-Error ("Failed: " + ($failures -join ', '))
  exit 1
}
Write-Host "All $($modules.Count) controller test modules passed."
