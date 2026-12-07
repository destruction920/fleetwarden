#!/bin/sh
# Runs inside a Linux build container (see build_linux.py), so file modes and links are real Linux ones.
#   /src   the repository (read-only)      /dl  verified downloads      /wheels/<arch>  dependency wheels
#   /out   where the packages go
# Arguments: <version, PEP 440> <package version, semver> <arch: x86_64|aarch64> ...
set -eu
VERSION=$1; PKG_VERSION=$2; shift 2
PY=3.12
mkdir -p /tmp/nfpm && tar -xzf /dl/nfpm.tar.gz -C /tmp/nfpm nfpm
NFPM=/tmp/nfpm/nfpm

# the build machine's own runtime (x86_64) installs the wheels and compiles for every architecture
mkdir -p /tmp/host && tar -xzf /dl/python-x86_64.tar.gz -C /tmp/host
HOSTPY=/tmp/host/python/bin/python3

for ARCH in "$@"; do
    case "$ARCH" in x86_64) PKG_ARCH=amd64; PLAT=x86_64 ;; aarch64) PKG_ARCH=arm64; PLAT=aarch64 ;; *) echo "unknown arch $ARCH"; exit 1 ;; esac
    STAGE=/tmp/stage-$ARCH
    APP=$STAGE/opt/fleetwarden
    rm -rf "$STAGE"; mkdir -p "$APP/bin"
    tar -xzf "/dl/python-$ARCH.tar.gz" -C "$APP"
    mv "$APP/python" "$APP/runtime"
    RT=$APP/runtime
    LIB=$RT/lib/python$PY

    # only what the portal needs from the runtime
    rm -rf "$LIB/test" "$LIB/idlelib" "$LIB/tkinter" "$LIB/turtledemo" "$LIB/ensurepip" "$LIB/lib2to3" "$LIB/turtle.py" \
           "$LIB/site-packages/"pip* "$RT/include" "$RT/share" "$RT/bin/"pip* "$RT/bin/idle"* "$RT/bin/pydoc"* \
           "$RT"/lib/libtcl* "$RT"/lib/libtk* "$RT"/lib/tcl* "$RT"/lib/tk* "$LIB"/lib-dynload/_tkinter* \
           "$LIB"/lib-dynload/_test* "$LIB"/lib-dynload/xxlimited*

    "$HOSTPY" -m pip install --quiet --disable-pip-version-check --root-user-action=ignore --no-index --find-links "/wheels/$ARCH" \
        --only-binary=:all: --implementation cp --python-version "$PY" \
        --platform "manylinux2014_$PLAT" --platform "manylinux_2_17_$PLAT" --platform "manylinux_2_28_$PLAT" \
        --target "$LIB/site-packages" -r /wheels/requirements.txt

    mkdir -p "$LIB/site-packages/fleetwarden"
    (cd /src/fleetwarden && tar --exclude=__pycache__ --exclude='*.pyc' -cf - .) | tar -xf - -C "$LIB/site-packages/fleetwarden"
    mkdir -p "$LIB/site-packages/fleetwarden/docs" && cp /src/docs/*.md "$LIB/site-packages/fleetwarden/docs/"
    find "$LIB/site-packages" -name __pycache__ -prune -exec rm -rf {} +
    "$HOSTPY" -m compileall -q -j 0 --invalidation-mode unchecked-hash "$LIB" >/dev/null

    sed 's/\r$//' /src/packaging/linux/fleetwarden > "$APP/bin/fleetwarden"
    for f in LICENSE NOTICE; do cp "/src/$f" "$APP/$f"; done
    chmod -R u=rwX,go=rX "$APP"
    chmod 0755 "$APP/bin/fleetwarden"

    # deb and rpm
    mkdir -p /tmp/pkg
    for f in fleetwarden.service fleetwarden.conf nfpm.yaml; do sed 's/\r$//' "/src/packaging/linux/$f" > "/tmp/pkg/$f"; done
    mkdir -p /tmp/pkg/scripts
    for f in /src/packaging/linux/scripts/*.sh; do sed 's/\r$//' "$f" > "/tmp/pkg/scripts/$(basename "$f")"; done
    mkdir -p /tmp/pkgsrc/packaging/linux && cp -r /tmp/pkg/. /tmp/pkgsrc/packaging/linux/ && cp /src/LICENSE /src/NOTICE /tmp/pkgsrc/
    sed -e "s|\${PKG_ARCH}|$PKG_ARCH|g" -e "s|\${PKG_VERSION}|$PKG_VERSION|g" -e "s|\${STAGE}|$STAGE|g" \
        -e "s|\${SRC}|/tmp/pkgsrc|g" /tmp/pkg/nfpm.yaml > "/tmp/pkg/nfpm-$ARCH.yaml"
    for PACKAGER in deb rpm; do
        "$NFPM" package --config "/tmp/pkg/nfpm-$ARCH.yaml" --packager "$PACKAGER" --target /out/ >/dev/null
    done

    # a plain archive for any Linux: unpack and run fleetwarden/bin/fleetwarden
    mkdir -p "$APP/extras" && cp /tmp/pkg/fleetwarden.service /tmp/pkg/fleetwarden.conf "$APP/extras/"
    tar -C "$STAGE/opt" -czf "/out/fleetwarden-$VERSION-linux-$ARCH.tar.gz" fleetwarden
    echo "built $ARCH"
done
ls -1 /out
