document.addEventListener('DOMContentLoaded', function() {
    // Load existing profile data
    loadProfileData();

    // Set up event listeners
    document.getElementById('save-profile').addEventListener('click', saveProfileChanges);
    document.getElementById('block-button').addEventListener('click', blockUser);

    // Load blocked users list
    loadBlockedUsers();
});

function loadProfileData() {
    document.getElementById('save-profile').disabled = true;
    fetch('/api/get_profile', {
        method: 'GET',
        credentials: 'same-origin',
        headers: {
            'Content-Type': 'application/json',
        }
    })
    .then(response => response.json())
    .then(data => {
        if (!data.success) throw new Error('Profile unavailable');
        document.getElementById('email').value = data.email;
        document.getElementById('name').value = data.name;
        document.getElementById('phone').value = data.phone || '';
        document.getElementById('save-profile').disabled = false;
    })
    .catch(error => {
        showMessage('error-message', 'Could not load your profile. Refresh to try again.');
    });
}

// Function to validate phone number format
function isValidPhoneNumber(phone) {
  // Regex to allow only digits 0-9 and characters + - ( )
  const phoneRegex = /^[0-9()+\-\s]*$/;
  return phoneRegex.test(phone);
}

function saveProfileChanges() {
    const name = document.getElementById('name').value;
    const phone = document.getElementById('phone').value;

    // Validate phone number format
    if (phone && !isValidPhoneNumber(phone)) {
        alert('Phone number can only contain digits 0-9 and the characters +, -, (, and )');
        return;
    }

    fetch('/api/update_profile', {
        method: 'POST',
        credentials: 'same-origin',
        headers: {
            'Content-Type': 'application/json',
        },
        body: JSON.stringify({
            email: document.getElementById('email').value,
            name: name,
            phone: phone
        })
    })
    .then(response => response.json())
    .then(data => {
        if (data.success) {
            document.getElementById('profile-icon').textContent = data.name.slice(0, 1).toUpperCase();
            showMessage('success-message', 'Profile updated successfully!');
        } else {
            showMessage('error-message', 'Error updating profile: ' + data.error);
        }
    })
    .catch(error => {
        console.error('Error updating profile:', error);
        showMessage('error-message', 'Error updating profile. Please try again.');
    });
}

function blockUser() {
    const uniToBlock = document.getElementById('block-uni').value.trim();
    if (!uniToBlock) {
        showMessage('error-message', 'Please enter a UNI to block');
        return;
    }

    fetch('/api/block_user', {
        method: 'POST',
        credentials: 'same-origin',
        headers: {
            'Content-Type': 'application/json',
        },
        body: JSON.stringify({
            blocked_uni: uniToBlock
        })
    })
    .then(response => response.json())
    .then(data => {
        if (data.success) {
            document.getElementById('block-uni').value = '';
            loadBlockedUsers();
            showMessage('success-message', 'User blocked successfully!');
        } else {
            showMessage('error-message', 'Error blocking user: ' + data.error);
        }
    })
    .catch(error => {
        console.error('Error blocking user:', error);
        showMessage('error-message', 'Error blocking user. Please try again.');
    });
}

function loadBlockedUsers() {
    fetch('/api/get_blocked_users', {
        method: 'GET',
        credentials: 'same-origin',
        headers: {
            'Content-Type': 'application/json',
        }
    })
    .then(response => response.json())
    .then(data => {
        const blockedList = document.getElementById('blocked-unis-list');
        const noBlocksMessage = document.getElementById('no-blocks-message');

        blockedList.innerHTML = '';

        if (data.blocked_users && data.blocked_users.length > 0) {
            noBlocksMessage.style.display = 'none';
            data.blocked_users.forEach(block => {
                const li = document.createElement('li');
                li.style.margin = '5px 0';
                li.style.padding = '8px';
                li.style.backgroundColor = '#f5f5f5';
                li.style.borderRadius = '4px';
                li.style.display = 'flex';
                li.style.justifyContent = 'space-between';
                li.style.alignItems = 'center';

                const uniSpan = document.createElement('span');
                uniSpan.textContent = block.label;

                const unblockButton = document.createElement('button');
                unblockButton.textContent = 'Unblock';
                unblockButton.style.backgroundColor = '#4CAF50';
                unblockButton.style.color = 'white';
                unblockButton.style.border = 'none';
                unblockButton.style.padding = '5px 10px';
                unblockButton.style.borderRadius = '4px';
                unblockButton.style.cursor = 'pointer';
                unblockButton.onclick = () => unblockUser(block.id);
                li.appendChild(uniSpan);
                li.appendChild(unblockButton);
                blockedList.appendChild(li);
            });
        } else {
            noBlocksMessage.style.display = 'block';
        }
    })
    .catch(error => {
        console.error('Error loading blocked users:', error);
    });
}

function unblockUser(blockId) {
    fetch('/api/unblock_user', {
        method: 'POST',
        credentials: 'same-origin',
        headers: {
            'Content-Type': 'application/json',
        },
        body: JSON.stringify({
            block_id: blockId
        })
    })
    .then(response => response.json())
    .then(data => {
        if (data.success) {
            loadBlockedUsers();
            showMessage('success-message', 'User unblocked successfully!');
        } else {
            showMessage('error-message', 'Error unblocking user: ' + data.error);
        }
    })
    .catch(error => {
        console.error('Error unblocking user:', error);
        showMessage('error-message', 'Error unblocking user. Please try again.');
    });
}

function showMessage(elementId, message) {
    const element = document.getElementById(elementId);
    element.textContent = message;
    element.style.display = 'block';

    // Hide other message
    const otherElementId = elementId === 'success-message' ? 'error-message' : 'success-message';
    document.getElementById(otherElementId).style.display = 'none';

    // Hide message after 3 seconds
    setTimeout(() => {
        element.style.display = 'none';
    }, 3000);
}
