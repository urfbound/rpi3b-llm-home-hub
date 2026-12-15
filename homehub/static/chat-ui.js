(() => {
  function setBusy(prompt, sendButton, busy) {
    prompt.disabled = Boolean(busy);
    sendButton.disabled = Boolean(busy);
  }

  function beginSubmission(form, prompt, sendButton, FormDataConstructor = FormData) {
    const formData = new FormDataConstructor(form);
    setBusy(prompt, sendButton, true);
    return formData;
  }

  function setWorkingStatus(textElement, ellipsisElement, message, working) {
    if (textElement.textContent !== message) textElement.textContent = message;
    ellipsisElement.hidden = !working;
  }

  function runningPresentation(phase) {
    switch (phase) {
      case 'reasoning': return { icon: '🧠', label: 'Reasoning' };
      case 'composing': return { icon: '🗣️', label: 'Composing response' };
      default: return { icon: '', label: 'Working' };
    }
  }

  const api = { beginSubmission, runningPresentation, setBusy, setWorkingStatus };
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
  if (typeof window !== 'undefined') window.HomeHubChatUI = api;
})();
