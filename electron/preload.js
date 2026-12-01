const { contextBridge, ipcRenderer } = require('electron');

contextBridge.exposeInMainWorld('desktop', {
  setAutoStart: (enabled) => ipcRenderer.invoke('set-auto-start', enabled),
  openDataDir: () => ipcRenderer.invoke('open-data-dir'),
  versions: {
    electron: process.versions.electron,
    chrome: process.versions.chrome,
  },
});
