#!/usr/bin/env bash
# Build the strict blackbox image, or the variant that also has physics simulators
# (prompt version N_I, approach.simulators=true):
#
#   bash docker/build_strict_blackbox.sh             # robocode-strict-blackbox
#   bash docker/build_strict_blackbox.sh simulators  # robocode-strict-blackbox-simulators
#
# Tags and versions match strict_blackbox_image() and STRICT_SIMULATORS in
# src/robocode/utils/strict_blackbox.py.
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
TAG=robocode-strict-blackbox
SIMULATOR_PACKAGES=""
case "${1:-}" in
    "") ;;
    simulators)
        TAG+=-simulators
        SIMULATOR_PACKAGES="pymunk==7.1.0 Box2D==2.3.10 pybullet-arm64==3.2.8 mujoco==3.3.7"
        ;;
    *) echo "usage: $0 [simulators]" >&2; exit 1 ;;
esac

echo "Building ${TAG} from ${REPO_ROOT} ..."
docker build \
    --tag "${TAG}" \
    --file "${REPO_ROOT}/docker/Dockerfile.strict-blackbox" \
    --build-arg "USER_UID=$(id -u)" \
    --build-arg "USER_GID=$(id -g)" \
    --build-arg "SIMULATOR_PACKAGES=${SIMULATOR_PACKAGES}" \
    "${REPO_ROOT}"
echo "Done. Image tagged: ${TAG}"
