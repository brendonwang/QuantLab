export function shellQuote(value: string) {
  return `'${value.replaceAll("'", "'\\''")}'`;
}

export function settingsCommands(dataDir?: string) {
  if (!dataDir) return null;
  const app = '"$HOME/Library/Application Support/QuantLab/app/scripts/quantlab"';
  const activeDataDir = shellQuote(dataDir);
  return {
    backup: `APP=${app}
state_output=$(QUANTLAB_DATA_DIR=${activeDataDir} "$APP" backup-state 2>/dev/null)
status_code=$?
case "$status_code:$state_output" in
  0:running) state=running ;;
  1:stopped) state=stopped ;;
  *) echo "Cannot safely determine the QuantLab service state; backup was not started." >&2; exit 1 ;;
esac
backup_status=0
if [ "$state" = running ]; then
  if QUANTLAB_DATA_DIR=${activeDataDir} "$APP" stop; then
    QUANTLAB_DATA_DIR=${activeDataDir} "$APP" backup "$HOME/QuantLab-backup.zip" || backup_status=$?
  else
    backup_status=$?
  fi
  if QUANTLAB_DATA_DIR=${activeDataDir} "$APP" start; then
    restart_status=0
  else
    restart_status=$?
  fi
else
  QUANTLAB_DATA_DIR=${activeDataDir} "$APP" backup "$HOME/QuantLab-backup.zip" || backup_status=$?
  restart_status=0
fi
if [ "$backup_status" -ne 0 ] && [ "$restart_status" -ne 0 ]; then
  echo "Backup failed (exit $backup_status); restarting QuantLab also failed (exit $restart_status)." >&2
  exit "$backup_status"
elif [ "$backup_status" -ne 0 ]; then
  echo "Backup failed (exit $backup_status)." >&2
  exit "$backup_status"
elif [ "$restart_status" -ne 0 ]; then
  echo "Backup succeeded, but restarting QuantLab failed (exit $restart_status)." >&2
  exit "$restart_status"
fi`,
    restore: `APP=${app}\nQUANTLAB_DATA_DIR=${activeDataDir} "$APP" stop && QUANTLAB_DATA_DIR=${activeDataDir} "$APP" restore "$HOME/QuantLab-backup.zip" "$HOME/Library/Application Support/QuantLab-restored" && QUANTLAB_DATA_DIR="$HOME/Library/Application Support/QuantLab-restored" "$APP" start`,
    reset: `APP=${app}\nQUANTLAB_DATA_DIR=${activeDataDir} "$APP" stop && QUANTLAB_DATA_DIR=${activeDataDir} "$APP" reset-data`,
  };
}
