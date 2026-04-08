(() => {
    const shell = document.querySelector("[data-chatbot-shell]");
    if (!shell) return;

    const toggle = shell.querySelector("[data-chatbot-toggle]");
    const panel = shell.querySelector("[data-chatbot-panel]");
    const closeButton = shell.querySelector("[data-chatbot-close]");
    const form = shell.querySelector("[data-chatbot-form]");
    const messages = shell.querySelector("[data-chatbot-messages]");
    const input = form?.querySelector("textarea[name='message']");

    const appendMessage = (text, role) => {
        const article = document.createElement("article");
        article.className = `chatbot-message chatbot-message-${role}`;
        article.textContent = text;
        messages.appendChild(article);
        messages.scrollTop = messages.scrollHeight;
    };

    const setOpen = (isOpen) => {
        panel.hidden = !isOpen;
        if (isOpen && input) {
            input.focus();
        }
    };

    toggle?.addEventListener("click", () => {
        setOpen(panel.hidden);
    });

    closeButton?.addEventListener("click", () => {
        setOpen(false);
    });

    form?.addEventListener("submit", async (event) => {
        event.preventDefault();
        const message = input?.value.trim();
        if (!message) return;

        appendMessage(message, "user");
        input.value = "";
        appendMessage("Thinking...", "bot");

        try {
            const response = await fetch("/api/chatbot", {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({ message }),
            });
            const data = await response.json();
            messages.lastElementChild?.remove();
            appendMessage(data.reply || "I could not answer that just now.", "bot");
        } catch (_error) {
            messages.lastElementChild?.remove();
            appendMessage("I could not reach the guide just now. Try again in a moment.", "bot");
        }
    });
})();
