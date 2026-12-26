const backendUrlInput = document.getElementById('backendUrl');
const authTokenInput = document.getElementById('authToken');
const saveBtn = document.getElementById('save');
const savedMsg = document.getElementById('saved');

chrome.storage.local.get(['backendUrl', 'authToken'], (result) => {
  // Blank means automatic. The default address saved by earlier versions counts too.
  const saved = result.backendUrl || '';
  backendUrlInput.value = /^https?:\/\/127\.0\.0\.1:8000\/?$/.test(saved) ? '' : saved;
  authTokenInput.value = result.authToken || '';
});

saveBtn.addEventListener('click', () => {
  chrome.storage.local.set({
    backendUrl: backendUrlInput.value.trim(),
    authToken: authTokenInput.value.trim(),
  }, () => {
    savedMsg.style.display = 'inline';
    setTimeout(() => { savedMsg.style.display = 'none'; }, 2000);
  });
});
