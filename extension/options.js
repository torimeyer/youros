const DEFAULT_BACKEND_URL = 'https://127.0.0.1:8000';
const backendUrlInput = document.getElementById('backendUrl');
const authTokenInput = document.getElementById('authToken');
const saveBtn = document.getElementById('save');
const savedMsg = document.getElementById('saved');

chrome.storage.local.get(['backendUrl', 'authToken'], (result) => {
  backendUrlInput.value = result.backendUrl || DEFAULT_BACKEND_URL;
  authTokenInput.value = result.authToken || '';
});

saveBtn.addEventListener('click', () => {
  chrome.storage.local.set({
    backendUrl: backendUrlInput.value.trim() || DEFAULT_BACKEND_URL,
    authToken: authTokenInput.value.trim(),
  }, () => {
    savedMsg.style.display = 'inline';
    setTimeout(() => { savedMsg.style.display = 'none'; }, 2000);
  });
});
