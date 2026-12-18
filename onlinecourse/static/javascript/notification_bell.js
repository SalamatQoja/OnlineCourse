// Счётчик в шапке: раз в 30 секунд спрашиваем число непрочитанных. Пока вкладка скрыта — не опрашиваем.
(function () {
    var bell = document.getElementById('nt-bell');
    var badge = document.getElementById('nt-badge');
    if (!bell || !badge) return;

    function render(count) {
        if (count > 0) {
            badge.hidden = false;
            badge.textContent = count > 99 ? '99+' : String(count);
        } else {
            badge.hidden = true;
        }
    }

    function poll() {
        if (document.hidden) return;
        fetch(bell.dataset.url, {credentials: 'same-origin', headers: {'X-Requested-With': 'XMLHttpRequest'}})
            .then(function (r) {
                return r.ok ? r.json() : null;
            })
            .then(function (data) {
                if (data) render(data.count);
            })
            .catch(function () {
            });     // сеть/сессия пропали — просто пропускаем цикл
    }

    setInterval(poll, 30000);
    document.addEventListener('visibilitychange', function () {
        if (!document.hidden) poll();
    });
})();