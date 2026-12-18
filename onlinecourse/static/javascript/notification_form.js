// Показываем только нужное поле: «Студент» или «Курс» — в зависимости от выбранной аудитории.
(function () {
    var form = document.getElementById('notice-form');
    if (!form) return;
    var radios = form.querySelectorAll('input[name=audience]');
    var blocks = form.querySelectorAll('[data-audience]');

    function update() {
        var current = '';
        radios.forEach(function (r) {
            if (r.checked) current = r.value;
        });
        blocks.forEach(function (b) {
            b.style.display = (b.dataset.audience === current) ? '' : 'none';
        });
    }

    radios.forEach(function (r) {
        r.addEventListener('change', update);
    });
    update();
})();