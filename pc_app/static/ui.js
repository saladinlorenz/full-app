// UI utility functions
// Toast notifications
window.showToast = function(message, type = "info", timeout = 4000) {
  const toast = document.createElement("div");
  toast.className = `toast ${type}`;
  toast.textContent = message;
  document.body.appendChild(toast);
  setTimeout(() => toast.remove(), timeout);
};

// Spinner handling (adds .spinner element inside a button)
window.showSpinner = function(btn) {
  if (!btn) return;
  btn.disabled = true;
  const spinner = document.createElement("span");
  spinner.className = "spinner";
  btn.prepend(spinner);
};

window.hideSpinner = function(btn) {
  if (!btn) return;
  btn.disabled = false;
  const spinner = btn.querySelector('.spinner');
  if (spinner) spinner.remove();
};

// Simple modal (uses native <dialog> if available)
window.openModal = function(contentHTML) {
  let dialog = document.querySelector('dialog');
  if (!dialog) {
    dialog = document.createElement('dialog');
    dialog.setAttribute('role', 'dialog');
    document.body.appendChild(dialog);
  }
  dialog.innerHTML = `<div class="modalContent">${contentHTML}</div><button class="btn btnPrimary" id="closeModalBtn">Fermer</button>`;
  dialog.showModal();
  document.getElementById('closeModalBtn').addEventListener('click', () => dialog.close());
};

window.closeModal = function() {
  const dialog = document.querySelector('dialog');
  if (dialog) dialog.close();
};
