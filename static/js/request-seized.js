(() => {
    const section = document.getElementById('rf-seized');
    const form = section.closest('form');
    const seized = form.elements.is_seized_property;
    const pledge = form.elements.is_pledged_property;
    const applied = form.elements.seized_preset_applied;
    const details = document.getElementById('rf-seized-details');
    const notice = document.getElementById('rf-seized-applied');
    const preset = JSON.parse(document.getElementById('seized-preset').textContent);

    function sync() {
        // A rejected POST with both boxes checked must still allow either correction.
        pledge.disabled = seized.checked && !pledge.checked;
        seized.disabled = pledge.checked && !seized.checked;
        details.hidden = !seized.checked;
        notice.hidden = !seized.checked || !(applied && applied.value === '1');
    }

    function applyPreset() {
        for (const [name, value] of Object.entries(preset)) {
            const field = form.elements[name];
            field.value = value;
            field.dispatchEvent(new Event('change', { bubbles: true }));
        }
        if (applied) applied.value = '1';
        sync();
        notice.hidden = false;
    }

    seized.addEventListener('change', () => {
        if (seized.checked && !pledge.checked && applied && applied.value !== '1') {
            applyPreset();
        }
        sync();
    });
    pledge.addEventListener('change', sync);
    document.getElementById('rf-seized-preset').addEventListener('click', () => {
        if (seized.checked && !pledge.checked) applyPreset();
    });
    sync();
})();
