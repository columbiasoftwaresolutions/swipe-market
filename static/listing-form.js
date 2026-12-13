(() => {
  const form = document.getElementById('listingForm');
  const editing = form.dataset.editing === 'true';
  const { date, price, start_time: start, end_time: end, listing_type: kind, weeks } = form.elements;
  const free = document.getElementById('free-swipe');
  const payments = document.getElementById('payment-method-group');
  const halls = document.getElementById('dining-hall-group');
  const submit = document.getElementById('post-listing-submit');
  const paymentTerms = document.getElementById('payment-terms');
  let previousPrice = '';

  // Only a new listing can inherit feed choices. Edited values and server
  // validation responses already contain the student's selections.
  function prefill() {
    const query = new URLSearchParams(location.search);
    const role = query.get('type');
    if (role === 'buyer' || role === 'seller') kind.value = role;
    for (const [group, key] of [[halls, 'hall'], [payments, 'payment']]) {
      const value = query.get(key);
      if (!group || !value || value === 'Any') continue;
      const option = [...group.querySelectorAll('input')].find(box => box.value === value);
      if (option) option.checked = true;
    }
    if (free && query.get('payment') === 'Free') price.value = '0';
    const when = query.get('date');
    // The server supplies the New York calendar day. UTC is just for adding
    // one day without shifting it across a device time zone or DST change.
    if (when === 'tomorrow') {
      const next = new Date(date.min + 'T00:00:00Z');
      next.setUTCDate(next.getUTCDate() + 1);
      date.value = next.toISOString().slice(0, 10);
    } else if (when === 'now' || when === 'today') {
      const now = new Intl.DateTimeFormat('en-US', {
        timeZone: 'America/New_York', hourCycle: 'h23', hour: '2-digit', minute: '2-digit',
      }).format(new Date());
      // No end time remains after 23:59. Keep the next valid default then.
      if (now < '23:59') {
        if (date.value !== date.min || end.value <= now) {
          date.value = date.min;
          start.value = now;
          // The page may have loaded after the original time window ended.
          end.value = now >= '23:00' ? '23:59' : String(Number(now.slice(0, 2)) + 1).padStart(2, '0') + now.slice(2);
        } else if (when === 'now') {
          start.value = now;
        }
      }
    }
  }
  if (!editing && form.dataset.postback !== 'true') prefill();

  // Choosing a specific option replaces "Any" and vice versa, including by keyboard.
  function checkGroup(group, message) {
    const boxes = [...group.querySelectorAll('input')];
    const validate = () => boxes[0].setCustomValidity(
      group.disabled || boxes.some(box => box.checked) ? '' : message
    );
    group.addEventListener('change', event => {
      if (event.target.checked) {
        for (const box of boxes) {
          if (box !== event.target && (event.target.value === 'Any' || box.value === 'Any')) {
            box.checked = false;
          }
        }
      }
      validate();
    });
    return validate;
  }
  const validateHalls = checkGroup(halls, 'Choose a dining hall or Any.');
  const validateMethods = payments && checkGroup(payments, 'Choose a payment method or Any.');

  function updateForm() {
    const buying = kind.value === 'buyer';
    const offering = kind.value === 'seller';
    const isFree = !free || price.valueAsNumber === 0;
    if (free) {
      free.checked = isFree;
      // Keep the field usable while the student types a decimal such as 0.50.
      document.getElementById('amount-field').hidden = isFree && document.activeElement !== price;
      document.getElementById('price-label').textContent =
        buying ? 'I’ll pay ($)' : offering ? 'I’ll charge ($)' : 'Price per swipe ($)';
      document.getElementById('free-label').textContent =
        buying ? 'Request a free swipe' : offering ? 'Donate a swipe' : 'Free swipe';
    }
    if (paymentTerms) paymentTerms.hidden = isFree;
    if (payments) {
      payments.disabled = isFree;
      payments.hidden = isFree;
    }
    if (!editing) {
      document.getElementById('repeat-detail').hidden = weeks.value === '1';
      document.getElementById('repeat-summary').textContent = weeks.value === '1'
        ? 'Repeat weekly' : 'Weekly for ' + weeks.value + ' weeks';
      if (buying || offering) {
        document.getElementById('cancel-listing').href = buying ? '/?type=seller' : '/?type=buyer';
      }
      submit.textContent = weeks.value !== '1' ? 'Post ' + weeks.value + ' listings'
        : buying ? 'Post request' : offering ? (isFree ? 'Post donation' : 'Post offer') : 'Post listing';
    }
    end.setCustomValidity(start.value && end.value && start.value >= end.value
      ? 'Choose an end time after the start time on the same day.' : '');
    validateHalls();
    if (validateMethods) validateMethods();
  }

  free?.addEventListener('change', () => {
    if (free.checked) {
      previousPrice = price.value;
      price.value = '0';
    } else {
      price.value = previousPrice;
      document.getElementById('amount-field').hidden = false;
      price.focus();
    }
  });
  if (free) document.getElementById('free-option').hidden = false;
  price.addEventListener('blur', updateForm);
  form.addEventListener('change', updateForm);
  for (const input of [price, start, end]) input.addEventListener('input', updateForm);
  form.addEventListener('submit', event => {
    if (submit.disabled || !requireSignIn(event)) {
      event.preventDefault();
      return;
    }
    submit.disabled = true;
    submit.textContent = editing ? 'Saving…' : 'Posting…';
  });
  window.addEventListener('pageshow', () => {
    submit.disabled = false;
    if (editing) submit.textContent = 'Save changes';
    updateForm();
  });
  updateForm();
})();
