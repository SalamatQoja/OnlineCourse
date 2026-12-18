// Ждём webhook: пока заказ pending, раз в 2 секунды спрашиваем статус; изменился — перезагружаем страницу.
(function () {
    var box = document.getElementById('pay-status');
    if (!box || box.dataset.status !== 'pending') return;
    var tries = 0;
    var timer = setInterval(function () {
        tries += 1;
        if (tries > 30) {
            clearInterval(timer);
            return;
        }
        fetch(box.dataset.url, {credentials: 'same-origin', headers: {'X-Requested-With': 'XMLHttpRequest'}})
            .then(function (r) {
                return r.json();
            })
            .then(function (d) {
                if (d.status !== 'pending') {
                    clearInterval(timer);
                    window.location.reload();
                }
            })
            .catch(function () {
            });
    }, 2000);
})();