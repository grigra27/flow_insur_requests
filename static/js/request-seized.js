(() => {
    const section = document.getElementById('rf-seized');
    const form = section.closest('form');
    const seized = form.elements.is_seized_property;
    const pledge = form.elements.is_pledged_property;
    const choice = document.getElementById('rf-seized-choice');
    const create = document.getElementById('rf-create-request');
    const choiceTitle = document.getElementById('rf-seized-choice-title');
    const choiceNote = document.getElementById('rf-seized-choice-note');
    const initialChoiceTitle = choiceTitle?.textContent;
    const initialChoiceNote = choiceNote?.textContent;
    const applied = form.elements.seized_preset_applied;
    const details = document.getElementById('rf-seized-details');
    const notice = document.getElementById('rf-seized-applied');
    const preset = JSON.parse(document.getElementById('seized-preset').textContent);

    function sync() {
        // A rejected POST with both boxes checked must still allow either correction.
        pledge.disabled = seized.checked && !pledge.checked;
        seized.disabled = pledge.checked && !seized.checked;
        details.hidden = !seized.checked;
        if (choice) {
            const pending = choice.dataset.choice !== (seized.checked ? 'seized' : 'ordinary');
            create.disabled = pending;
            choice.classList.toggle('alert-warning', pending);
            choice.classList.toggle('alert-light', !pending);
            const changing = pending && choice.dataset.choice !== '';
            choiceTitle.textContent = changing ? 'Требуется подтверждение сценария' : initialChoiceTitle;
            choiceNote.textContent = changing ? 'Выберите сценарий для этого файла перед созданием заявки.' : initialChoiceNote;
        }
        notice.hidden = !seized.checked || !(applied && applied.value === '1');
    }

    function applyPreset() {
        for (const [name, value] of Object.entries(preset)) {
            const field = form.elements[name];
            if (field.type === 'checkbox') field.checked = value;
            else field.value = value;
            field.dispatchEvent(new Event('change', { bubbles: true }));
        }
        if (applied) applied.value = '1';
        sync();
        notice.hidden = false;
    }

    seized.addEventListener('change', () => {
        if (seized.checked && !pledge.checked && !choice && applied && applied.value !== '1') {
            applyPreset();
        }
        sync();
    });
    pledge.addEventListener('change', sync);
    document.getElementById('rf-seized-preset').addEventListener('click', (event) => {
        event.preventDefault();
        if (seized.checked && !pledge.checked) applyPreset();
    });
    sync();
})();
