#!/bin/sh
# Install Amussis as a persistent uv tool.
#
# Usage:
#   curl -fsSL https://raw.githubusercontent.com/limbonggg/Amussis/main/install.sh | sh
#   sh install.sh --help
set -eu
umask 077

REPO_URL="https://github.com/limbonggg/Amussis"
UV_BOOTSTRAP_VERSION="0.14.0"
UV_BOOTSTRAP_URL="https://astral.sh/uv/${UV_BOOTSTRAP_VERSION}/install.sh"
UV_BOOTSTRAP_SHA256="1cf969be5fcc047c827961e3d01261692caa370a456a3c422cdb1e8baed247f3"

REF="${AMUSSIS_REF:-main}"
REF_EXPLICIT=0
EXTRAS="${AMUSSIS_EXTRAS:-full}"
PYTHON="${AMUSSIS_PYTHON:-3.11}"
PYPI_VERSION=""
FORCE=0
DRY_RUN=0
OFFLINE=0
MODIFY_PATH=0
UNINSTALL=0
TMP_DIR=""

cleanup() {
    if [ -n "$TMP_DIR" ] && [ -d "$TMP_DIR" ]; then
        rm -rf "$TMP_DIR"
    fi
}
trap cleanup 0
trap 'exit 130' 1 2 15

info() {
    printf 'install: %s\n' "$*"
}

die() {
    printf 'install: error: %s\n' "$*" >&2
    exit 1
}

usage_error() {
    printf 'install: error: %s\n' "$*" >&2
    exit 2
}

usage() {
    cat <<'USAGE'
Install Amussis as a persistent uv tool.

Usage:
  install.sh [options]

Options:
  --ref REF           Git ref (branch, tag, or commit) to install (default: main)
  --git-ref REF       Alias for --ref
  --version VERSION   Install an exact PyPI release (when one is published)
  --extras EXTRAS     Optional dependency extras, comma separated (default: full)
  --core              Alias for --extras '' (zero-dependency core)
  --python VERSION    Python version requested from uv (default: 3.11)
  --force             Replace an existing amussis executable not owned by uv
  --offline           Pass --offline to uv (uv and artifacts must be cached)
  --modify-path       Run `uv tool update-shell` if the bin directory is not on PATH
  --uninstall         Uninstall the uv-managed amussis tool
  --dry-run           Print the resolved plan and commands without changing anything
  -h, --help          Show this help

Environment:
  AMUSSIS_REF        Default for --ref
  AMUSSIS_EXTRAS     Default for --extras
  AMUSSIS_PYTHON     Default for --python

The installer bootstraps uv only when uv is not already available. It never
uses sudo and does not edit your shell configuration unless --modify-path is
given. For a reproducible install, pass a tag or commit to --ref instead of a
moving branch.

Windows: run this under WSL, or install uv with PowerShell and run the
equivalent `uv tool install` command. See docs/reference/ci.md for CI usage.
USAGE
}

download() {
    url=$1
    dest=$2
    if command -v curl >/dev/null 2>&1; then
        curl --proto '=https' --tlsv1.2 -fsSL "$url" -o "$dest"
    elif command -v wget >/dev/null 2>&1; then
        wget -q -O "$dest" "$url"
    else
        die "curl or wget is required to download $url"
    fi
}

sha256_of() {
    file=$1
    if command -v sha256sum >/dev/null 2>&1; then
        sha256sum "$file" | cut -d ' ' -f 1
    elif command -v shasum >/dev/null 2>&1; then
        shasum -a 256 "$file" | cut -d ' ' -f 1
    else
        return 1
    fi
}

print_command() {
    printf 'would run:'
    for arg in "$@"; do
        case "$arg" in
            *[!A-Za-z0-9._/@%+=:,+-]*) printf " '%s'" "$arg" ;;
            *) printf ' %s' "$arg" ;;
        esac
    done
    printf '\n'
}

validate_ref() {
    case "$REF" in
        ''|-*|*[!A-Za-z0-9._/@+-]*) usage_error "invalid git ref: $REF" ;;
    esac
}

validate_extras() {
    case "$EXTRAS" in
        *[!A-Za-z0-9_,-]*) usage_error "invalid extras: $EXTRAS" ;;
        ,*|*,|*,,*) usage_error "invalid extras: $EXTRAS" ;;
    esac
}

validate_python() {
    case "$PYTHON" in
        ''|*[!0-9.]*|.*|*.|*..*) usage_error "invalid Python version: $PYTHON" ;;
    esac
}

validate_version() {
    [ -n "$PYPI_VERSION" ] || return 0
    case "$PYPI_VERSION" in
        [!0-9]*|*[!A-Za-z0-9.!+_-]*) usage_error "invalid package version: $PYPI_VERSION" ;;
    esac
}

detect_platform() {
    os=$(uname -s 2>/dev/null || printf unknown)
    arch=$(uname -m 2>/dev/null || printf unknown)
    case "$os" in
        Linux|Darwin) ;;
        MINGW*|MSYS*|CYGWIN*)
            die "native Windows shell detected; use WSL or install uv with PowerShell and run the equivalent uv tool install command"
            ;;
        *) die "unsupported operating system: $os" ;;
    esac
    case "$arch" in
        x86_64|amd64|aarch64|arm64) ;;
        *) die "unsupported architecture: $arch" ;;
    esac
    info "detected ${os}/${arch}"
}

while [ $# -gt 0 ]; do
    case "$1" in
        -h|--help) usage; exit 0 ;;
        --ref|--git-ref)
            [ $# -ge 2 ] || usage_error "$1 requires a value"
            REF=$2; REF_EXPLICIT=1; shift 2 ;;
        --ref=*|--git-ref=*)
            REF=${1#*=}; REF_EXPLICIT=1; shift ;;
        --version)
            [ $# -ge 2 ] || usage_error "--version requires a value"
            PYPI_VERSION=$2; shift 2 ;;
        --version=*) PYPI_VERSION=${1#*=}; shift ;;
        --extras)
            [ $# -ge 2 ] || usage_error "--extras requires a value"
            EXTRAS=$2; shift 2 ;;
        --extras=*) EXTRAS=${1#*=}; shift ;;
        --core) EXTRAS=""; shift ;;
        --python)
            [ $# -ge 2 ] || usage_error "--python requires a value"
            PYTHON=$2; shift 2 ;;
        --python=*) PYTHON=${1#*=}; shift ;;
        --force) FORCE=1; shift ;;
        --offline) OFFLINE=1; shift ;;
        --modify-path) MODIFY_PATH=1; shift ;;
        --uninstall) UNINSTALL=1; shift ;;
        --dry-run) DRY_RUN=1; shift ;;
        --) shift; break ;;
        -*) usage_error "unknown option: $1 (try --help)" ;;
        *) usage_error "unexpected argument: $1 (try --help)" ;;
    esac
done
[ $# -eq 0 ] || usage_error "unexpected argument: $1 (try --help)"

if [ -n "$PYPI_VERSION" ] && [ "$REF_EXPLICIT" -eq 1 ]; then
    usage_error "--version and --ref are mutually exclusive"
fi
validate_ref
validate_extras
validate_python
validate_version
detect_platform

UV_BIN=""
if command -v uv >/dev/null 2>&1; then
    UV_BIN=$(command -v uv)
elif [ -x "${HOME}/.local/bin/uv" ]; then
    UV_BIN="${HOME}/.local/bin/uv"
elif [ -x "${HOME}/.cargo/bin/uv" ]; then
    UV_BIN="${HOME}/.cargo/bin/uv"
fi

if [ "$UNINSTALL" -eq 1 ]; then
    [ -n "$UV_BIN" ] || die "uv is required to uninstall amussis"
    if [ "$DRY_RUN" -eq 1 ]; then
        print_command "$UV_BIN" tool uninstall amussis
    else
        "$UV_BIN" tool uninstall amussis
    fi
    exit 0
fi

if [ -z "$UV_BIN" ]; then
    if [ "$OFFLINE" -eq 1 ]; then
        die "uv is not installed and --offline prevents bootstrapping it"
    fi
    if [ "$DRY_RUN" -eq 1 ]; then
        UV_BIN="uv"
        info "dry-run: uv is not installed; would bootstrap uv ${UV_BOOTSTRAP_VERSION}"
    else
        TMP_DIR=$(mktemp -d "${TMPDIR:-/tmp}/amussis-install.XXXXXX")
        info "Downloading uv ${UV_BOOTSTRAP_VERSION}"
        download "$UV_BOOTSTRAP_URL" "$TMP_DIR/uv-install.sh"
        actual_sha=$(sha256_of "$TMP_DIR/uv-install.sh") || die "no sha256 tool available to verify the uv installer"
        [ "$actual_sha" = "$UV_BOOTSTRAP_SHA256" ] || die "uv installer checksum mismatch"
        sh -n "$TMP_DIR/uv-install.sh" || die "downloaded uv installer is not valid shell"
        UV_NO_MODIFY_PATH=1 sh "$TMP_DIR/uv-install.sh"
        UV_BIN=""
        for candidate in "${UV_INSTALL_DIR:-}" "${XDG_BIN_HOME:-}" "${HOME}/.local/bin" "${HOME}/.cargo/bin"; do
            if [ -n "$candidate" ] && [ -x "$candidate/uv" ]; then
                UV_BIN="$candidate/uv"
                break
            fi
        done
        [ -n "$UV_BIN" ] || die "uv was installed but its executable was not found"
    fi
fi

if [ -n "$PYPI_VERSION" ]; then
    if [ -n "$EXTRAS" ]; then
        REQUIREMENT="amussis[${EXTRAS}]==${PYPI_VERSION}"
    else
        REQUIREMENT="amussis==${PYPI_VERSION}"
    fi
else
    if [ -n "$EXTRAS" ]; then
        PACKAGE="amussis[${EXTRAS}]"
    else
        PACKAGE="amussis"
    fi
    REQUIREMENT="${PACKAGE} @ git+${REPO_URL}.git@${REF}"
fi

set -- tool install --no-config --python "$PYTHON"
[ "$FORCE" -eq 1 ] && set -- "$@" --force
[ "$OFFLINE" -eq 1 ] && set -- "$@" --offline
set -- "$@" "$REQUIREMENT"

BIN_DIR="${UV_TOOL_BIN_DIR:-${XDG_BIN_HOME:-${HOME}/.local/bin}}"

if [ "$DRY_RUN" -eq 1 ]; then
    print_command "$UV_BIN" "$@"
    if [ "$MODIFY_PATH" -eq 1 ]; then
        case ":${PATH}:" in
            *":${BIN_DIR}:"*) info "dry-run: ${BIN_DIR} is already on PATH" ;;
            *) print_command "$UV_BIN" tool update-shell ;;
        esac
    fi
    exit 0
fi

info "Installing Amussis"
"$UV_BIN" "$@"

if [ "$MODIFY_PATH" -eq 1 ]; then
    case ":${PATH}:" in
        *":${BIN_DIR}:"*) ;;
        *) "$UV_BIN" tool update-shell || info "Could not update shell configuration; add ${BIN_DIR} to PATH manually." ;;
    esac
fi

AMUSSIS_BIN="${BIN_DIR}/amussis"
if [ -x "$AMUSSIS_BIN" ]; then
    "$AMUSSIS_BIN" --version
else
    info "Installed, but ${AMUSSIS_BIN} was not found; check uv's tool bin directory."
fi

info "Amussis installed."
case ":${PATH}:" in
    *":${BIN_DIR}:"*) ;;
    *) info "Add ${BIN_DIR} to PATH for this shell: export PATH=\"${BIN_DIR}:\$PATH\"" ;;
esac
info "Run: amussis --help"
