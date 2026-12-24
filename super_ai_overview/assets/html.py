"""The answer card's static footer markup."""

INTERACTIVE_HTML = '''
                    <div id="sxng-footer" class="sxng-footer" style="display:none;">
                        <div class="sxng-actions">
                            <button class="sxng-btn" id="btn-copy" title="Copy to clipboard">
                                <svg viewBox="0 0 24 24"><path d="M16 1H4C2.9 1 2 1.9 2 3V17H4V3H16V1M19 5H8C6.9 5 6 5.9 6 7V21C6 22.1 6.9 23 8 23H19C20.1 23 21 22.1 21 21V7C21 5.9 20.1 5 19 5M19 21H8V7H19V21Z"/></svg>
                            </button>
                            <button class="sxng-btn" id="btn-regen" title="Regenerate answer">
                                <svg viewBox="0 0 24 24"><path d="M17.65 6.35C16.2 4.9 14.21 4 12 4C7.58 4 4.01 7.58 4.01 12C4.01 16.42 7.58 20 12 20C15.73 20 18.84 17.45 19.73 14H17.65C16.83 16.33 14.61 18 12 18C8.69 18 6 15.31 6 12C6 8.69 8.69 6 12 6C13.66 6 15.14 6.69 16.22 7.78L13 11H20V4L17.65 6.35Z"/></svg>
                            </button>
                        </div>
                        <form id="sxng-action-form" class="sxng-input-wrapper">
                            <div class="sxng-input-field">
                                <div class="sxng-input-row">
                                    <textarea id="sxng-action-input" class="sxng-input" placeholder="Ask anything" aria-label="Ask a follow-up" autocomplete="off" rows="1"></textarea>
                                </div>
                                <button type="submit" id="btn-action" class="sxng-input-submit" title="Send / Continue">
                                    <svg viewBox="0 0 24 24"><path d="M19,7V11H5.83L9.41,7.41L8,6L2,12L8,18L9.41,16.59L5.83,13H21V7H19Z"/></svg>
                                </button>
                            </div>
                        </form>
                    </div>
'''
