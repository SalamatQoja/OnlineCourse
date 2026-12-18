// Подсказка скидки в форме покупки. Это только показ: итоговую сумму считает сервер.
(function () {
    var box = document.getElementById('promo-box');
    if (!box) return;
    var input = box.querySelector('input[name=promo_code]');
    var btn = document.getElementById('promo-apply');
    var msg = document.getElementById('promo-msg');
    var final = document.getElementById('pay-final');
    var base = final ? final.textContent : '';
    btn.addEventListener('click', function () {
        var code = input.value.trim();
        if (!code) {
            msg.textContent = '';
            if (final) final.textContent = base;
            return;
        }
        var data = new FormData();
        data.append('code', code);
        data.append('course_slug', box.dataset.course);
        fetch(box.dataset.url, {
            method: 'POST', body: data, credentials: 'same-origin',
            headers: {'X-CSRFToken': box.dataset.csrf}
        })
            .then(function (r) {
                return r.json();
            })
            .then(function (d) {
                if (d.ok) {
                    msg.className = 'pay-ok';
                    msg.textContent = 'Скидка ' + d.discount + '. К оплате: ' + d.final;
                    if (final) final.textContent = d.final;
                } else {
                    msg.className = 'pay-err';
                    msg.textContent = d.error;
                    if (final) final.textContent = base;
                }
            })
            .catch(function () {
                msg.className = 'pay-err';
                msg.textContent = 'Ошибка сети';
            });
    });
})();