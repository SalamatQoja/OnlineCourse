// static/javascript/certificate_status.js
// Пока PDF формируется в фоне, страница сама опрашивает сервер и перезагружается, когда файл готов.
(function () {
    var box = document.querySelector('[data-cert-status-url]');
    if (!box) return;

    var url = box.getAttribute('data-cert-status-url');
    var attempts = 0;

    var timer = setInterval(function () {
        attempts += 1;
        if (attempts > 60) {            // примерно 2 минуты — дальше не опрашиваем
            clearInterval(timer);
            return;
        }
        fetch(url, {credentials: 'same-origin'})
            .then(function (response) {
                return response.json();
            })
            .then(function (data) {
                if (data.status !== 'pending') {
                    clearInterval(timer);
                    window.location.reload();
                }
            })
            .catch(function () { /* сеть моргнула — попробуем в следующий раз */
            });
    }, 2000);
})();