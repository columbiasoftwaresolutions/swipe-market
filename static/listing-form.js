(() => {
  const form = document.getElementById('listingForm');
  const editing = form.dataset.editing === 'true';
  const { price, start_time: start, end_time: end, listing_type: kind, weeks } = form.elements;
  const free = document.getElementById('free-swipe');
  const payments = document.getElementById('payment-method-group');
  const halls = document.getElementById('dining-hall-group');
  const submit = document.getElementById('post-listing-submit');
  let previousPrice = '';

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
    const isFree = price.valueAsNumber === 0;
    free.checked = isFree;
    if (payments) {
      payments.disabled = isFree;
      payments.hidden = isFree;
    }
    document.getElementById('price-label').textContent =
      form.dataset.testHolds === '1' ? 'Test credit per swipe ($)'
        : buying ? 'I’ll pay ($)' : offering ? 'I’ll charge ($)' : 'Price per swipe ($)';
    document.getElementById('free-label').textContent =
      buying ? 'Request free' : offering ? 'Donate' : 'Free swipe';
    document.getElementById('price-help').textContent =
      isFree ? 'This swipe is free. No payment is needed.' : 'Enter $0 for a free swipe.';

    if (!editing) {
      document.getElementById('repeat-detail').hidden = weeks.value === '1';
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

  free.addEventListener('change', () => {
    if (free.checked) {
      previousPrice = price.value;
      price.value = '0';
    } else {
      price.value = previousPrice;
      price.focus();
    }
  });
  document.getElementById('free-option').hidden = false;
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
