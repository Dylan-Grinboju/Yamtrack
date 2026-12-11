# Rebuild the Yamtrack image from this checkout and restart the container on Albert.
#   pwsh deploy-albert\build.ps1
$ErrorActionPreference = 'Stop'
$repo = Split-Path $PSScriptRoot -Parent
$version = (git -C $repo describe --tags --always --dirty) + '-fork'
$stack = '/mnt/host/c/Users/dylan/My_Data/All-jellyfin-media-server-Main/stacks/isyrr'

docker build -t yamtrack-fork:latest --build-arg "VERSION=$version" $repo
if ($LASTEXITCODE) { exit $LASTEXITCODE }

# Run compose from the same /mnt/host/c stack path Dockge uses, so the container
# keeps the compose labels Dockge manages the stack with (works without Dockge running).
docker run --rm -v /var/run/docker.sock:/var/run/docker.sock -v "${stack}:${stack}" -w $stack `
  docker:cli docker compose up -d --no-deps yamtrack
