const hiddenAnswers = [];
function hideNativeAnswers() {
    const container = box.closest('#answers') || box.parentElement;
    if (!container) return;
    Array.from(container.children).forEach(el => {
        if (el === box || el.contains(box)) return;
        hiddenAnswers.push([el, el.style.display]);
        el.style.display = 'none';
    });
}
function restoreNativeAnswers() {
    if (conversation.turns.some(t => t.role === 'assistant')) return;
    while (hiddenAnswers.length) {
        const [el, d] = hiddenAnswers.pop();
        el.style.display = d;
    }
}
hideNativeAnswers();
