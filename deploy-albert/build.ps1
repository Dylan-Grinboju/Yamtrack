# Rebuild the Yamtrack image from this checkout and restart the container on Albert.
#   pwsh deploy-albert\build.ps1
$ErrorActionPreference = 'Stop'
$repo = Split-Path $PSScriptRoot -Parent
$version = (git -C $repo describe --tags --always --dirty) + '-fork'

docker build -t yamtrack-fork:latest --build-arg "VERSION=$version" $repo
if ($LASTEXITCODE) { exit $LASTEXITCODE }

# Run compose inside Dockge so the stack keeps the paths and labels Dockge manages it with.
docker exec -w /mnt/host/c/Users/dylan/My_Data/All-jellyfin-media-server-Main/stacks/isyrr dockge `
  docker compose up -d yamtrack
