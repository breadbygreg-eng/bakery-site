(function (global) {
    function setupPhotoLightbox() {
        const box = document.getElementById('photoLightbox');
        const img = document.getElementById('lightboxImg');
        const title = document.getElementById('lightboxTitle');
        const tasting = document.getElementById('lightboxTasting');
        const ingredients = document.getElementById('lightboxIngredients');
        const closeBtn = document.getElementById('lightboxClose');
        if (!box) return;

        function openBox(btn) {
            img.src = btn.getAttribute('data-photo') || '';
            img.alt = btn.getAttribute('data-name') || 'Artisan Sourdough Loaf';
            title.textContent = btn.getAttribute('data-name') || '';
            const notesText = (btn.getAttribute('data-tasting') || '').trim();
            const ingText = (btn.getAttribute('data-ingredients') || '').trim();
            tasting.textContent = notesText;
            tasting.style.display = notesText ? 'block' : 'none';
            ingredients.textContent = ingText ? ('Ingredients: ' + ingText) : '';
            ingredients.style.display = ingText ? 'block' : 'none';
            box.classList.add('open');
            box.setAttribute('aria-hidden', 'false');
            document.body.style.overflow = 'hidden';
        }

        function closeBox() {
            box.classList.remove('open');
            box.setAttribute('aria-hidden', 'true');
            document.body.style.overflow = '';
        }

        document.querySelectorAll('.item-thumb-btn').forEach(btn => {
            btn.addEventListener('click', () => openBox(btn));
        });
        if (closeBtn) closeBtn.addEventListener('click', closeBox);
        box.addEventListener('click', (e) => { if (e.target === box) closeBox(); });
        document.addEventListener('keydown', (e) => {
            if (e.key === 'Escape' && box.classList.contains('open')) closeBox();
        });
    }

    function setAreaActive(el, active) {
        if (!el) return;
        el.style.display = active ? 'block' : 'none';
        el.querySelectorAll('select, input, textarea').forEach(field => {
            field.disabled = !active;
        });
    }

    function togglePickupAreas(selectedValue, areaMap, specialDeliveryOption) {
        Object.values(areaMap || {}).forEach(areaId => {
            setAreaActive(document.getElementById(areaId), false);
        });
        const deliveryArea = document.getElementById('deliveryArea');
        const deliveryInput = document.getElementById('deliveryAddress');
        setAreaActive(deliveryArea, false);
        if (deliveryInput) deliveryInput.required = false;

        const targetAreaId = areaMap ? areaMap[selectedValue] : null;
        if (targetAreaId) {
            setAreaActive(document.getElementById(targetAreaId), true);
        }
        if (specialDeliveryOption && selectedValue === specialDeliveryOption && deliveryArea) {
            setAreaActive(deliveryArea, true);
            if (deliveryInput) deliveryInput.required = true;
        }
    }

    function initSubmitReset(buttonId, defaultLabel) {
        window.addEventListener('pageshow', () => {
            const btn = document.getElementById(buttonId);
            if (btn) {
                btn.disabled = false;
                if (defaultLabel) btn.innerText = defaultLabel;
            }
        });
    }

    global.AiaraBakery = {
        setupPhotoLightbox,
        togglePickupAreas,
        initSubmitReset,
    };
})(window);
