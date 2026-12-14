// static/javascript/layout.js — открытие/закрытие меню на телефоне (общий для учителя и студента)
(function () {
    var root = document.querySelector('.tl, .sl');
    if (!root) return;

    document.addEventListener('click', function (event) {
        if (event.target.closest('[data-nav-toggle]')) {
            root.classList.toggle('is-open');
        }
    });

    document.addEventListener('keydown', function (event) {
        if (event.key === 'Escape') root.classList.remove('is-open');
    });
})();