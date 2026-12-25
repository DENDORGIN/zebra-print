#!/usr/bin/env bash
set -euo pipefail

APP_ID="zebra-print"
SERVICE_ID="Zebra Print"
HEALTH_CHECK_TIMEOUT=3
INSTALL_MARKER="zebra-print-managed-v2"

DATA_HOME="${XDG_DATA_HOME:-${HOME:?HOME is required}/.local/share}"
if [[ "$DATA_HOME" != /* ]]; then
    DATA_HOME="${HOME:?HOME is required}/.local/share"
fi

APP_DIR="$DATA_HOME/$APP_ID"
DESKTOP_DIR="$DATA_HOME/applications"
ICON_DIR="$DATA_HOME/icons/hicolor/scalable/apps"
DESKTOP_FILE="$DESKTOP_DIR/$APP_ID.desktop"
ICON_FILE="$ICON_DIR/$APP_ID.svg"
LAUNCHER_FILE="$APP_DIR/zebra-print-launcher"
HEALTH_CHECK_FILE="$APP_DIR/zebra-print-health-check"
MARKER_FILE="$APP_DIR/.managed-install"
MANAGED_NAMES=(desktop icon launcher health-check)
MANAGED_TARGETS=("$DESKTOP_FILE" "$ICON_FILE" "$LAUNCHER_FILE" "$HEALTH_CHECK_FILE")
MANAGED_HASHES=()

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
DESKTOP_TEMPLATE="$SCRIPT_DIR/zebra-print.desktop.in"
ICON_SOURCE="$SCRIPT_DIR/zebra-print.svg"
LAUNCHER_SOURCE="$SCRIPT_DIR/zebra-print-launcher"
HEALTH_CHECK_SOURCE="$SCRIPT_DIR/zebra-print-health-check"

temporary_files=()

cleanup() {
    local file
    for file in "${temporary_files[@]}"; do
        rm -f -- "$file"
    done
}
trap cleanup EXIT

log() { printf '%s\n' "$*" >&2; }

usage() {
    cat <<EOF
Використання: $0 [--launcher-only] [--remove] [--help]

Встановлює ярлик Zebra Print у меню застосунків Linux (XDG).

Без опцій: запускає docker compose up --build -d, чекає на готовність і встановлює ярлик.
  --launcher-only   встановити ярлик для вже запущеного сервісу (без docker compose)
  --remove          видалити лише файли ярлика, встановлені цим скриптом
  --help            показати це повідомлення
EOF
}

has_browser() {
    local browser
    for browser in chromium chromium-browser google-chrome-stable google-chrome chrome; do
        if command -v "$browser" >/dev/null 2>&1; then
            return 0
        fi
    done
    return 1
}

check_deps() {
    local mode="$1"
    local missing=0
    local command_name

    for command_name in bash curl zenity; do
        if ! command -v "$command_name" >/dev/null 2>&1; then
            log "Відсутня залежність: $command_name"
            missing=1
        fi
    done

    if [[ "$mode" == install ]] && { ! command -v docker >/dev/null 2>&1 || ! docker compose version >/dev/null 2>&1; }; then
        log "Відсутня залежність: docker compose (Compose plugin)"
        missing=1
    fi

    if ! has_browser; then
        log "Відсутня залежність: Chromium або Chrome з режимом --app"
        missing=1
    fi

    if [[ "$missing" -eq 1 ]]; then
        zenity --error --title="$SERVICE_ID" --text="Не знайдено всі залежності хоста. Дивіться повідомлення у терміналі." 2>/dev/null || true
        return 1
    fi
}

file_hash() {
    local result
    result="$(sha256sum -- "$1")" || return 1
    printf '%s' "${result%% *}"
}

check_hash_tool() {
    if ! command -v sha256sum >/dev/null 2>&1; then
        log "Відсутня залежність інсталятора: sha256sum (coreutils)"
        return 1
    fi
}

file_matches_hash() {
    local path="$1"
    local expected="$2"
    local actual

    [[ -f "$path" && ! -L "$path" ]] || return 1
    actual="$(file_hash "$path")" || return 1
    [[ "$actual" == "$expected" ]]
}

read_install_manifest() {
    local -a lines=()
    local index name digest

    [[ -f "$MARKER_FILE" && ! -L "$MARKER_FILE" ]] || return 1
    mapfile -t lines < "$MARKER_FILE"
    [[ "${#lines[@]}" -eq 5 && "${lines[0]}" == "$INSTALL_MARKER" ]] || return 1

    MANAGED_HASHES=()
    for index in 0 1 2 3; do
        read -r name digest <<< "${lines[index + 1]}"
        [[ "$name" == "${MANAGED_NAMES[index]}" && "$digest" =~ ^[[:xdigit:]]{64}$ ]] || return 1
        MANAGED_HASHES+=("$digest")
    done
}

check_install_targets() {
    local index path

    if [[ -e "$MARKER_FILE" || -L "$MARKER_FILE" ]]; then
        if ! read_install_manifest; then
            log "Маніфест ярлика пошкоджений або має невідому версію: $MARKER_FILE"
            return 1
        fi

        for index in 0 1 2 3; do
            path="${MANAGED_TARGETS[index]}"
            if [[ -e "$path" || -L "$path" ]] && ! file_matches_hash "$path" "${MANAGED_HASHES[index]}"; then
                log "Файл ярлика змінено після встановлення. Інсталяцію зупинено: $path"
                return 1
            fi
        done
        return 0
    fi

    for path in "${MANAGED_TARGETS[@]}"; do
        if [[ -e "$path" || -L "$path" ]]; then
            log "Файл уже існує й не належить інсталятору: $path"
            return 1
        fi
    done
}

write_install_manifest() {
    local temporary index digest
    local -a staged_targets=("$@")

    [[ "${#staged_targets[@]}" -eq 4 ]] || return 1

    temporary="$(mktemp "$APP_DIR/.managed-install.XXXXXX")"
    temporary_files+=("$temporary")
    printf '%s\n' "$INSTALL_MARKER" > "$temporary"
    for index in 0 1 2 3; do
        digest="$(file_hash "${staged_targets[index]}")" || return 1
        printf '%s %s\n' "${MANAGED_NAMES[index]}" "$digest" >> "$temporary"
    done
    chmod 600 "$temporary"
    STAGED_FILE="$temporary"
}

escape_desktop_exec() {
    local path="$1"
    local escaped=""
    local character
    local index
    local backslash=$'\\'
    local backtick=$'\x60'

    if [[ "$path" == *$'\n'* ]]; then
        log "Шлях до ярлика не може містити символ переносу рядка: $path"
        return 1
    fi

    for ((index = 0; index < ${#path}; index++)); do
        character="${path:index:1}"
        case "$character" in
            "$backslash")
                escaped+=$'\\'
                escaped+=$'\\'
                escaped+=$'\\'
                escaped+=$'\\'
                ;;
            '"')
                escaped+=$'\\'
                escaped+=$'\\'
                escaped+='"'
                ;;
            "$backtick")
                escaped+=$'\\'
                escaped+=$'\\'
                escaped+="$backtick"
                ;;
            '$')
                escaped+=$'\\'
                escaped+=$'\\'
                escaped+='$'
                ;;
            '%') escaped+='%%' ;;
            *) escaped+="$character" ;;
        esac
    done

    printf '"%s"' "$escaped"
}

write_temp_copy() {
    local source="$1"
    local target="$2"
    local mode="$3"
    local temporary

    temporary="$(mktemp "$target.tmp.XXXXXX")"
    temporary_files+=("$temporary")
    cp -- "$source" "$temporary"
    chmod "$mode" "$temporary"
    STAGED_FILE="$temporary"
}

write_temp_desktop() {
    local target="$1"
    local escaped_launcher="$2"
    local line temporary

    temporary="$(mktemp "$DESKTOP_DIR/.$APP_ID.XXXXXX.desktop")"
    temporary_files+=("$temporary")
    while IFS= read -r line || [[ -n "$line" ]]; do
        if [[ "$line" == 'Exec=__LAUNCHER__' ]]; then
            printf 'Exec=bash %s\n' "$escaped_launcher"
        else
            printf '%s\n' "$line"
        fi
    done < "$DESKTOP_TEMPLATE" > "$temporary"
    chmod 644 "$temporary"
    if command -v desktop-file-validate >/dev/null 2>&1; then
        desktop-file-validate "$temporary"
    fi
    STAGED_FILE="$temporary"
}

install_files() {
    local launcher_temporary health_temporary icon_temporary desktop_temporary manifest_temporary escaped_launcher

    check_hash_tool || return 1
    mkdir -p -- "$APP_DIR" "$DESKTOP_DIR" "$ICON_DIR"
    check_install_targets || return 1

    write_temp_copy "$LAUNCHER_SOURCE" "$LAUNCHER_FILE" 755
    launcher_temporary="$STAGED_FILE"
    write_temp_copy "$HEALTH_CHECK_SOURCE" "$HEALTH_CHECK_FILE" 755
    health_temporary="$STAGED_FILE"
    write_temp_copy "$ICON_SOURCE" "$ICON_FILE" 644
    icon_temporary="$STAGED_FILE"
    escaped_launcher="$(escape_desktop_exec "$LAUNCHER_FILE")"
    write_temp_desktop "$DESKTOP_FILE" "$escaped_launcher"
    desktop_temporary="$STAGED_FILE"

    write_install_manifest "$desktop_temporary" "$icon_temporary" "$launcher_temporary" "$health_temporary"
    manifest_temporary="$STAGED_FILE"

    mv -f -- "$launcher_temporary" "$LAUNCHER_FILE"
    mv -f -- "$health_temporary" "$HEALTH_CHECK_FILE"
    mv -f -- "$icon_temporary" "$ICON_FILE"
    mv -f -- "$desktop_temporary" "$DESKTOP_FILE"

    if [[ -e "$MARKER_FILE" || -L "$MARKER_FILE" ]]; then
        mv -f -- "$manifest_temporary" "$MARKER_FILE"
    elif ln -- "$manifest_temporary" "$MARKER_FILE"; then
        rm -f -- "$manifest_temporary"
    else
        log "Не вдалося зареєструвати встановлені файли: $MARKER_FILE"
        return 1
    fi
    log "Ярлик встановлено: $DESKTOP_FILE"
}

wait_health() {
    local tries=30 attempt
    for ((attempt = 1; attempt <= tries; attempt++)); do
        if "$HEALTH_CHECK_SOURCE" "$HEALTH_CHECK_TIMEOUT" >/dev/null 2>&1; then
            return 0
        fi
        sleep 1
    done

    log "Сервіс $SERVICE_ID не став доступним за http://127.0.0.1:8765/healthz"
    zenity --error --title="$SERVICE_ID" --text="Сервіс не став доступним за http://127.0.0.1:8765. Перевірте, чи працює контейнер і чи порт 8765 вільний." 2>/dev/null || true
    return 1
}

remove_files() {
    local index path preserved=0

    if [[ ! -e "$MARKER_FILE" && ! -L "$MARKER_FILE" ]]; then
        log "Керовану інсталяцію ярлика не знайдено"
        return 0
    fi

    check_hash_tool || return 1
    if ! read_install_manifest; then
        log "Маніфест ярлика пошкоджений або має невідому версію: $MARKER_FILE"
        return 1
    fi

    for index in 0 1 2 3; do
        path="${MANAGED_TARGETS[index]}"
        if [[ -e "$path" || -L "$path" ]]; then
            if file_matches_hash "$path" "${MANAGED_HASHES[index]}"; then
                rm -f -- "$path"
            else
                log "Змінений файл залишено без змін: $path"
                preserved=1
            fi
        fi
    done

    rm -f -- "$MARKER_FILE"
    rmdir -- "$APP_DIR" 2>/dev/null || true
    if [[ "$preserved" -eq 1 ]]; then
        log "Видалено незмінені файли ярлика. Файли, змінені після встановлення, збережено."
    else
        log "Ярлик видалено: $DESKTOP_FILE"
    fi
}

main() {
    local mode=install
    while [[ $# -gt 0 ]]; do
        case "$1" in
            --launcher-only) mode=launcher-only; shift ;;
            --remove) mode=remove; shift ;;
            --help|-h) usage; exit 0 ;;
            *) log "Невідома опція: $1"; usage; exit 2 ;;
        esac
    done

    case "$mode" in
        remove)
            remove_files
            ;;
        install)
            check_deps install || return 1
            (cd "$REPO_DIR" && docker compose up --build -d)
            wait_health || return 1
            install_files
            ;;
        launcher-only)
            check_deps launcher-only || return 1
            if ! "$HEALTH_CHECK_SOURCE" 5 >/dev/null 2>&1; then
                log "Увага: сервіс не відповідає за http://127.0.0.1:8765/healthz. Ярлик відкриється після запуску сервісу."
            fi
            install_files
            ;;
    esac
}

main "$@"
