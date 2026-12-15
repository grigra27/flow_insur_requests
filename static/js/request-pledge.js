(() => {
    const section = document.getElementById('rf-pledge');
    const form = section.closest('form');
    const pledge = form.elements.is_pledged_property;
    const requestSum = form.elements.request_insurance_sum_from_insurers;
    const ownerOverride = form.elements.pledge_owner_name;
    const party = form.elements.insured_party;
    const seized = form.elements.is_seized_property;
    const client = form.elements.client_name;
    const details = document.getElementById('rf-pledge-details');
    const owner = document.getElementById('rf-pledge-owner');
    const title = document.getElementById('rf-client-details-title');
    const originalLabels = new Map(Array.from(party.options, option => [option.value, option.text]));
    let ordinaryParty = party.value;
    let pledgeParty = pledge.checked ? party.value : '';
    if (pledge.checked && !pledgeParty) {
        party.value = pledgeParty = 'lessee';
    }

    function updateDetails() {
        details.classList.toggle('d-none', !pledge.checked);
        requestSum.disabled = !pledge.checked;
        ownerOverride.disabled = !pledge.checked;
        title.textContent = pledge.checked ? 'Реквизиты клиента'
            : party.value === 'lessor' && !seized.checked ? 'Реквизиты лизингополучателя' : 'Реквизиты страхователя';
        for (const option of party.options) {
            if (pledge.checked && option.value) {
                option.text = option.value === 'lessee' ? 'Клиент' : section.dataset.beneficiary;
            } else {
                option.text = originalLabels.get(option.value);
            }
        }
        const clientName = client.value.trim() || 'клиент';
        owner.textContent = clientName;
        ownerOverride.placeholder = clientName;
    }

    pledge.addEventListener('change', () => {
        if (pledge.checked) {
            ordinaryParty = party.value;
            const defaultParty = section.dataset.newRequest === 'true' ? 'lessee' : ordinaryParty;
            party.value = pledgeParty || defaultParty || 'lessee';
        } else {
            pledgeParty = party.value;
            if (section.dataset.newRequest === 'true') {
                party.value = ordinaryParty;
            }
        }
        party.dispatchEvent(new Event('change', { bubbles: true }));
        updateDetails();
    });
    client.addEventListener('input', updateDetails);
    party.addEventListener('change', updateDetails);
    seized.addEventListener('change', updateDetails);
    updateDetails();
})();
