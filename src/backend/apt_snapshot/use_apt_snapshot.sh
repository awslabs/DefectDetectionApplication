#!/bin/sh
#
# Copyright 2026 Amazon Web Services, Inc.
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
#
# Point the apt steps of a backend image build at Ubuntu's snapshot service.
#
# An apt step installs what Ubuntu's archive offers on the day of the build,
# so two builds of one commit can hold different system packages. The
# snapshot service keeps the archive, and each PPA, as they were at any past
# moment. This script rewrites the image's apt sources so that every apt
# call after it, the calls inside the install scripts included, reads the
# archive as it was at a timestamp that a file of the repository names. The
# last call puts the sources back, so the finished image has the apt sources
# of its base image. README.md, section 4.9, says how a timestamp changes.
#
#   sh use_apt_snapshot.sh <snapshots file> <group>
#   sh use_apt_snapshot.sh <snapshots file> restore
#   sh use_apt_snapshot.sh <snapshots file> applies
#
# The snapshots file (apt_snapshot/<variant>/snapshots) has one entry per
# line. A line that starts with # is a comment. Anything else stops the
# script:
#
#   architecture arm64
#   release 22.04
#   group early ubuntu 20260904T174022Z
#   group early ppa:deadsnakes/ppa 20261214T053929Z
#   group main ubuntu 20261214T053929Z
#
# `architecture` and `release` name the image that the file is for, as
# `dpkg --print-architecture` and VERSION_ID of /etc/os-release give them. A
# group is a set of apt steps that read one state of the archive. Its
# `ubuntu` line names the timestamp for Ubuntu's archive. A PPA takes the
# same timestamp unless a line of the group names the PPA.
#
# <group>
#   In an image that the file is not for: one line that says so, and nothing
#   else. Otherwise:
#   1. Every entry of /etc/apt/sources.list and of the *.list and *.sources
#      files of /etc/apt/sources.list.d is rewritten, in the one-line form
#      and in the deb822 form (URIs:):
#        archive.ubuntu.com, security.ubuntu.com and ports.ubuntu.com
#            -> https://snapshot.ubuntu.com/ubuntu/<timestamp>/
#        ppa.launchpadcontent.net/<owner>/<name>/ubuntu
#            -> https://snapshot.ppa.launchpadcontent.net/<owner>/<name>/ubuntu/<timestamp>/
#      An entry that is rewritten already gets the group's timestamp. The
#      first time the script changes a file it keeps the original under
#      /apt_snapshot/original.
#   2. An entry of any other host stops the script, because its packages
#      would not be held. Two hosts are left as they are: NVIDIA's
#      repositories, which the service does not keep. Their packages come
#      with the base image or are named with exact versions, and
#      check_dpkg_packages.py holds them.
#   3. In an image without CA certificates: the one fetch described below.
#   4. `apt-get update`, and then the proof that apt read the snapshot: the
#      index of each rewritten source is under /var/lib/apt/lists. apt-get
#      update exits 0 when it could not reach a source, so the script looks
#      for the index by itself.
#   When the sources carry the group's timestamps already, the script says
#   so and does nothing.
# restore
#   Puts the kept originals back and removes /apt_snapshot/original.
# applies
#   Exit code 0 in an image that the file is for, 1 in any other. Prints
#   nothing.
#
# THE ONE FETCH WITHOUT THE CHECK OF THE SERVER'S TLS CERTIFICATE
#
# The snapshot service answers over https only, and the plain Ubuntu base
# image of src/backend/Dockerfile has no CA certificates: apt there cannot
# check the certificate of any server. So when the image has no file
# /etc/ssl/certs/ca-certificates.crt, and only then, the script fetches the
# package `ca-certificates` and the one package it depends on, `openssl`,
# from the snapshot with that check off.
# - What is switched off: the check of the server's TLS certificate, for the
#   host snapshot.ubuntu.com and no other, as options of two commands. No
#   file of the image's apt configuration is written.
# - For which fetch: one `apt-get update` that reads the `main` indexes of
#   the release, of -updates and of -security from the snapshot and nothing
#   else, and one `apt-get install` of `ca-certificates`. Every apt command
#   after these two, the `apt-get update` of this script included, runs with
#   the check on.
# - What still vouches for the two packages: apt checks, as always, the
#   signature of Ubuntu's archive key on each index, with the key that the
#   base image holds, and the SHA256 of each package against that signed
#   index. Neither check is switched off here or anywhere else. They are
#   what vouches for every package of that image today: its base reads
#   Ubuntu's archive over plain http.
# The other four base images hold CA certificates and never make this fetch.
#
# FOR THE TESTS
#
# With APT_SNAPSHOT_ROOT set, the script works on $APT_SNAPSHOT_ROOT/etc/apt
# and keeps the originals under $APT_SNAPSHOT_ROOT/apt_snapshot/original. It
# takes the image's architecture and release from APT_SNAPSHOT_ARCH and
# APT_SNAPSHOT_RELEASE, and runs no apt-get.
# test/backend-test/build_save_pkgs/test_use_apt_snapshot_script.py uses it.

set -eu

PREFIX="use_apt_snapshot:"
SERVICE=snapshot.ubuntu.com
PPA_SERVICE=snapshot.ppa.launchpadcontent.net

fail() {
    echo "$PREFIX ERROR: $*" >&2
    exit 2
}

[ $# -eq 2 ] || fail "usage: sh use_apt_snapshot.sh <snapshots file> <group>|restore|applies"
DATA=$1
MODE=$2

ROOT=${APT_SNAPSHOT_ROOT:-}
ROOT=${ROOT%/}
APT_DIR=$ROOT/etc/apt
LISTS=$ROOT/var/lib/apt/lists
CERTIFICATES=$ROOT/etc/ssl/certs/ca-certificates.crt
STATE=$ROOT/apt_snapshot
SAVED=$STATE/original

# ── The snapshots file ──────────────────────────────────────────────────────

# timestamp_of <group> <source>: the timestamp that the file names, or nothing.
timestamp_of() {
    printf '%s' "$ENTRIES" | while read -r entry_group entry_source entry_timestamp; do
        if [ "$entry_group" = "$1" ] && [ "$entry_source" = "$2" ]; then
            echo "$entry_timestamp"
        fi
    done
}

[ -f "$DATA" ] || fail "there is no file $DATA"
DATA_ARCH=""
DATA_RELEASE=""
ENTRIES=""
number=0
while read -r kind first second third extra || [ -n "$kind" ]; do
    number=$((number + 1))
    case "$kind" in
        "" | "#"*) continue ;;
    esac
    where="$DATA, line $number"
    case "$kind" in
        architecture)
            [ -n "$first" ] && [ -z "$second" ] || fail "$where is not \`architecture <name>\`"
            [ -z "$DATA_ARCH" ] || fail "$where names the architecture a second time"
            DATA_ARCH=$first
            ;;
        release)
            [ -n "$first" ] && [ -z "$second" ] || fail "$where is not \`release <version>\`"
            [ -z "$DATA_RELEASE" ] || fail "$where names the release a second time"
            DATA_RELEASE=$first
            ;;
        group)
            [ -n "$third" ] && [ -z "$extra" ] ||
                fail "$where is not \`group <name> ubuntu|ppa:<owner>/<name> <timestamp>\`"
            case "$first" in
                restore | applies | *[!a-z0-9-]*)
                    fail "$where: \`$first\` cannot be the name of a group" ;;
            esac
            case "$second" in
                ubuntu) ;;
                ppa:*/*/* | ppa:/* | ppa:*/ | ppa:*[!a-z0-9+./-]*)
                    fail "$where: \`$second\` is neither \`ubuntu\` nor \`ppa:<owner>/<name>\`" ;;
                ppa:*/*) ;;
                *) fail "$where: \`$second\` is neither \`ubuntu\` nor \`ppa:<owner>/<name>\`" ;;
            esac
            case "$third" in
                [0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9]T[0-9][0-9][0-9][0-9][0-9][0-9]Z) ;;
                *) fail "$where: \`$third\` is not a timestamp of the form YYYYMMDDTHHMMSSZ" ;;
            esac
            [ -z "$(timestamp_of "$first" "$second")" ] ||
                fail "$where names \`$second\` of the group \`$first\` a second time"
            ENTRIES="$ENTRIES$first $second $third
"
            ;;
        *)
            fail "$where is not an entry that this script reads (architecture, release, group)"
            ;;
    esac
done < "$DATA"
[ -n "$DATA_ARCH" ] || fail "$DATA names no architecture"
[ -n "$DATA_RELEASE" ] || fail "$DATA names no release"

# ── The image ───────────────────────────────────────────────────────────────

if [ -n "$ROOT" ]; then
    ARCH=${APT_SNAPSHOT_ARCH:-}
    RELEASE=${APT_SNAPSHOT_RELEASE:-}
    [ -n "$ARCH" ] && [ -n "$RELEASE" ] ||
        fail "with APT_SNAPSHOT_ROOT, APT_SNAPSHOT_ARCH and APT_SNAPSHOT_RELEASE have to be set"
else
    ARCH=$(dpkg --print-architecture)
    RELEASE=$(. /etc/os-release && echo "${VERSION_ID:-}")
fi

applies() {
    [ "$ARCH" = "$DATA_ARCH" ] && [ "$RELEASE" = "$DATA_RELEASE" ]
}

not_used() {
    echo "$PREFIX not used: $DATA is for $DATA_ARCH and Ubuntu $DATA_RELEASE," \
        "and this image is $ARCH and Ubuntu $RELEASE. apt reads its sources as they are."
}

# ── applies, restore ────────────────────────────────────────────────────────

if [ "$MODE" = applies ]; then
    if applies; then exit 0; else exit 1; fi
fi

if [ "$MODE" = restore ]; then
    if ! applies; then
        not_used
        exit 0
    fi
    if [ ! -d "$SAVED" ]; then
        echo "$PREFIX nothing to restore: this script has kept no original of a file of $APT_DIR"
        exit 0
    fi
    restored=0
    for saved in "$SAVED/sources.list" "$SAVED"/sources.list.d/*.list \
        "$SAVED"/sources.list.d/*.sources; do
        [ -f "$saved" ] || continue
        target=$APT_DIR/${saved#"$SAVED"/}
        # A file that a later step removed stays removed.
        [ -f "$target" ] || continue
        cp -p "$saved" "$target"
        restored=$((restored + 1))
    done
    rm -rf "$SAVED"
    echo "$PREFIX restored: the sources files of $APT_DIR are as they were before this script" \
        "changed them (files put back: $restored). apt reads the live archive again."
    exit 0
fi

# ── <group> ─────────────────────────────────────────────────────────────────

GROUP=$MODE
UBUNTU_TS=$(timestamp_of "$GROUP" ubuntu)
[ -n "$UBUNTU_TS" ] || fail "$DATA has no line \`group $GROUP ubuntu <timestamp>\`"
if ! applies; then
    not_used
    exit 0
fi

WORK=$(mktemp -d)
trap 'rm -rf "$WORK"' EXIT
: > "$WORK/held"

refuse() {
    echo "$PREFIX ERROR: $CURRENT_FILE names a source that this script does not know: $1" >&2
    echo "$PREFIX It points Ubuntu's archive and PPAs at the snapshot service and leaves" \
        "NVIDIA's repositories as they are. A package of another source would not be held:" \
        "name its version in the step that installs it and add the host to this script," \
        "or take the package from Ubuntu's archive." >&2
    exit 2
}

# new_uri <uri>: prints the URI that apt is to read in its place, and notes in
# $WORK/held what the entry now reads. Runs in a command substitution.
new_uri() {
    case "$1" in
        http://*) rest=${1#http://} ;;
        https://*) rest=${1#https://} ;;
        *) refuse "$1" ;;
    esac
    host=${rest%%/*}
    path=${rest#"$host"}
    path=${path#/}
    path=${path%/}
    case "$host" in
        archive.ubuntu.com | *.archive.ubuntu.com | security.ubuntu.com)
            [ "$path" = ubuntu ] || refuse "$1"
            ;;
        ports.ubuntu.com)
            [ "$path" = ubuntu-ports ] || [ -z "$path" ] || refuse "$1"
            ;;
        "$SERVICE")
            case "$path" in
                ubuntu/[0-9]*Z) ;;
                *) refuse "$1" ;;
            esac
            ;;
        ppa.launchpadcontent.net | ppa.launchpad.net | "$PPA_SERVICE")
            case "$host" in
                "$PPA_SERVICE") ppa=${path%/ubuntu/[0-9]*Z} ;;
                *) ppa=${path%/ubuntu} ;;
            esac
            case "$ppa" in
                "$path" | */*/* | /* | */ | "") refuse "$1" ;;
                */*) ;;
                *) refuse "$1" ;;
            esac
            timestamp=$(timestamp_of "$GROUP" "ppa:$ppa")
            timestamp=${timestamp:-$UBUNTU_TS}
            echo "ppa:$ppa $timestamp" >> "$WORK/held"
            echo "https://$PPA_SERVICE/$ppa/ubuntu/$timestamp/"
            return 0
            ;;
        repo.download.nvidia.com | developer.download.nvidia.com)
            echo "left $host" >> "$WORK/held"
            echo "$1"
            return 0
            ;;
        *)
            refuse "$1"
            ;;
    esac
    echo "ubuntu $UBUNTU_TS" >> "$WORK/held"
    echo "https://$SERVICE/ubuntu/$UBUNTU_TS/"
}

# uri_of_entry <line>: the URI of a one-line entry (deb or deb-src, options
# in brackets, URI, suite, components), or nothing for any other line.
uri_of_entry() {
    set -f
    # shellcheck disable=SC2086
    set -- $1
    set +f
    case "${1:-}" in
        deb | deb-src) shift ;;
        *) return 0 ;;
    esac
    case "${1:-}" in
        "["*)
            while [ $# -gt 0 ]; do
                case "$1" in
                    *"]")
                        shift
                        break
                        ;;
                esac
                shift
            done
            ;;
    esac
    printf '%s\n' "${1:-}"
}

# new_uris <uri>...: the URIs of a deb822 field, each as new_uri gives it.
new_uris() {
    result=""
    for uri in "$@"; do
        new=$(new_uri "$uri") || exit 2
        result="$result $new"
    done
    printf '%s\n' "${result# }"
}

# rewrite_line: sets OUT to what LINE becomes. KIND is list or deb822.
rewrite_line() {
    OUT=$LINE
    if [ "$KIND" = list ]; then
        uri=$(uri_of_entry "$LINE")
        if [ -n "$uri" ]; then
            new=$(new_uri "$uri") || exit 2
            OUT="${LINE%%"$uri"*}$new${LINE#*"$uri"}"
        fi
        return 0
    fi
    case "$LINE" in
        [Uu][Rr][Ii][Ss]:*)
            IN_URIS=yes
            head="${LINE%%:*}: "
            value=${LINE#*:}
            ;;
        " "* | "	"*)
            [ "$IN_URIS" = yes ] || return 0
            head=" "
            value=$LINE
            ;;
        *)
            IN_URIS=no
            return 0
            ;;
    esac
    set -f
    # shellcheck disable=SC2086
    old=$(printf '%s ' $value)
    # shellcheck disable=SC2086
    new=$(new_uris $value) || exit 2
    set +f
    if [ "${old% }" != "$new" ]; then
        OUT="$head$new"
    fi
}

# rewrite_file <file> <output>: the file with its entries rewritten. A last
# line without a line end stays without one.
rewrite_file() {
    CURRENT_FILE=$1
    case "$1" in
        *.sources) KIND=deb822 ;;
        *) KIND=list ;;
    esac
    IN_URIS=no
    : > "$2"
    while IFS= read -r LINE; do
        rewrite_line
        printf '%s\n' "$OUT" >> "$2"
    done < "$1"
    if [ -n "$LINE" ]; then
        rewrite_line
        printf '%s' "$OUT" >> "$2"
    fi
}

# 1 and 2. Rewrite every sources file into $WORK first: an entry that the
# script does not know stops it before any file of the image is changed.
files=0
changed=0
for file in "$APT_DIR/sources.list" "$APT_DIR"/sources.list.d/*.list \
    "$APT_DIR"/sources.list.d/*.sources; do
    [ -f "$file" ] || continue
    files=$((files + 1))
    rewrite_file "$file" "$WORK/new.$files"
    if ! cmp -s "$file" "$WORK/new.$files"; then
        changed=$((changed + 1))
        printf '%s\n' "$file" > "$WORK/changed.$files"
    fi
done
sort -u "$WORK/held" > "$WORK/held.sorted"
grep -q "^ubuntu " "$WORK/held.sorted" ||
    fail "no file of $APT_DIR names Ubuntu's archive: there is nothing to point at the snapshot"

# What apt reads now, for the lines that this script prints.
reads="Ubuntu's archive as of $UBUNTU_TS"
left=""
while read -r source detail; do
    case "$source" in
        ppa:*) reads="$reads, $source as of $detail" ;;
        left) left="$left $detail" ;;
    esac
done < "$WORK/held.sorted"
[ -z "$left" ] || reads="$reads; left as they are, the snapshot service does not keep them:$left"

if [ "$changed" -eq 0 ]; then
    echo "$PREFIX group $GROUP: nothing to do, the sources carry its timestamps already ($reads)"
    exit 0
fi

# The original that restore puts back must still be the whole of its file:
# with the same rewrite it has to give the same text. Checked for every file
# before one is written.
index=0
while [ "$index" -lt "$files" ]; do
    index=$((index + 1))
    [ -f "$WORK/changed.$index" ] || continue
    IFS= read -r file < "$WORK/changed.$index"
    saved=$SAVED/${file#"$APT_DIR"/}
    [ -f "$saved" ] || continue
    rewrite_file "$saved" "$WORK/again"
    cmp -s "$WORK/again" "$WORK/new.$index" ||
        fail "$file was changed by another step after this script had kept its original:" \
            "restore would lose that change. Add a source in a file of its own under" \
            "$APT_DIR/sources.list.d."
done

mkdir -p "$SAVED/sources.list.d"
index=0
while [ "$index" -lt "$files" ]; do
    index=$((index + 1))
    [ -f "$WORK/changed.$index" ] || continue
    IFS= read -r file < "$WORK/changed.$index"
    saved=$SAVED/${file#"$APT_DIR"/}
    [ -f "$saved" ] || cp -p "$file" "$saved"
    cat "$WORK/new.$index" > "$file"
done

if [ -n "$ROOT" ]; then
    echo "$PREFIX group $GROUP: the sources name $reads ($changed of $files sources files" \
        "rewritten). APT_SNAPSHOT_ROOT is set: apt-get was not run."
    exit 0
fi

# 3. The one fetch without the check of the server's TLS certificate, in an
# image that has no CA certificates. See the head of this file.
if [ ! -e "$CERTIFICATES" ]; then
    codename=$(. /etc/os-release && echo "${VERSION_CODENAME:-}")
    [ -n "$codename" ] || fail "/etc/os-release names no VERSION_CODENAME"
    bootstrap=$STATE/certificates.list
    {
        echo "deb https://$SERVICE/ubuntu/$UBUNTU_TS/ $codename main"
        echo "deb https://$SERVICE/ubuntu/$UBUNTU_TS/ $codename-updates main"
        echo "deb https://$SERVICE/ubuntu/$UBUNTU_TS/ $codename-security main"
    } > "$bootstrap"
    apt-get -o Acquire::https::snapshot.ubuntu.com::Verify-Peer=false \
        -o Acquire::https::snapshot.ubuntu.com::Verify-Host=false \
        -o Dir::Etc::sourcelist="$bootstrap" -o Dir::Etc::sourceparts=- \
        update
    apt-get -o Acquire::https::snapshot.ubuntu.com::Verify-Peer=false \
        -o Acquire::https::snapshot.ubuntu.com::Verify-Host=false \
        -o Dir::Etc::sourcelist="$bootstrap" -o Dir::Etc::sourceparts=- \
        install -y --no-install-recommends ca-certificates
    rm -f "$bootstrap"
    [ -e "$CERTIFICATES" ] ||
        fail "$CERTIFICATES is still missing after the install of ca-certificates"
    echo "$PREFIX this image had no CA certificates ($CERTIFICATES), and the snapshot service" \
        "answers over https only: ca-certificates and the package it depends on were fetched" \
        "from the snapshot of $UBUNTU_TS without the check of the server's TLS certificate," \
        "for $SERVICE and for this one fetch. apt checked the signature of each index and the" \
        "SHA256 of each package as always. Every apt command from here on checks the certificate."
fi

# 4. apt-get update, and the proof that it read each rewritten source.
apt-get update || fail "apt-get update failed with the sources of the group $GROUP"
while read -r source detail; do
    case "$source" in
        ubuntu) index_name="${SERVICE}_ubuntu_${detail}_dists_" ;;
        ppa:*)
            ppa=${source#ppa:}
            index_name="${PPA_SERVICE}_${ppa%%/*}_${ppa#*/}_ubuntu_${detail}_dists_"
            ;;
        *) continue ;;
    esac
    found=no
    for list in "$LISTS/$index_name"*_InRelease; do
        if [ -e "$list" ]; then
            found=yes
            break
        fi
    done
    [ "$found" = yes ] ||
        fail "apt-get update did not read $source as of $detail: there is no file" \
            "$LISTS/$index_name*_InRelease. apt-get update exits 0 when it cannot reach a" \
            "source, and the apt steps after it would then install nothing or something else."
done < "$WORK/held.sorted"

echo "$PREFIX group $GROUP: apt reads $reads ($changed of $files sources files rewritten)"
