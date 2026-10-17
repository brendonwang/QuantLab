export function shellQuote(value: string) {
  return `'${value.replaceAll("'", "'\\''")}'`;
}

export function settingsCommands(dataDir?: string) {
  if (!dataDir) return null;
  const app = '"$HOME/Library/Application Support/QuantLab/app/scripts/quantlab"';
  const activeDataDir = shellQuote(dataDir);
  return {
    backup: `APP=${app}\nQUANTLAB_DATA_DIR=${activeDataDir} "$APP" stop && QUANTLAB_DATA_DIR=${activeDataDir} "$APP" backup "$HOME/QuantLab-backup.zip"`,
    restore: `APP=${app}\nQUANTLAB_DATA_DIR=${activeDataDir} "$APP" stop && QUANTLAB_DATA_DIR=${activeDataDir} "$APP" restore "$HOME/QuantLab-backup.zip" "$HOME/Library/Application Support/QuantLab-restored" && QUANTLAB_DATA_DIR="$HOME/Library/Application Support/QuantLab-restored" "$APP" start`,
    reset: `APP=${app}\nQUANTLAB_DATA_DIR=${activeDataDir} "$APP" stop && QUANTLAB_DATA_DIR=${activeDataDir} "$APP" reset-data`,
  };
}
