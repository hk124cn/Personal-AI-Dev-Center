const { contextBridge, ipcRenderer } = require('electron');

contextBridge.exposeInMainWorld('electronAPI', {
  // Log viewer
  getLogs: () => ipcRenderer.invoke('get-logs'),
  clearLogs: () => ipcRenderer.invoke('clear-logs'),
  onLogLine: (callback) => {
    const handler = (_event, line) => callback(line);
    ipcRenderer.on('log-line', handler);
    return () => ipcRenderer.removeListener('log-line', handler);
  },
  // Check if running in Electron
  isElectron: true,
  // Native directory picker (returns '' on cancel / unsupported)
  // initialDir：项目当前本地路径，让对话框直接打开在那儿
  pickDirectory: (initialDir) => ipcRenderer.invoke('dialog:pickDirectory', initialDir),
});
