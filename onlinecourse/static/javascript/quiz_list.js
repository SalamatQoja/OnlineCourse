(function () {
    document.addEventListener('click', function (e) {
        const toggle = e.target.closest('.qd-dropdown-toggle');

        // Клик по кнопке-триггеру
        if (toggle) {
            const dropdown = toggle.closest('.qd-dropdown');
            const isOpen = dropdown.classList.toggle('is-open');
            toggle.setAttribute('aria-expanded', isOpen ? 'true' : 'false');
            // закрыть остальные открытые dropdown
            document.querySelectorAll('.qd-dropdown.is-open').forEach(function (d) {
                if (d !== dropdown) {
                    d.classList.remove('is-open');
                    const t = d.querySelector('.qd-dropdown-toggle');
                    if (t) t.setAttribute('aria-expanded', 'false');
                }
            });
            return;
        }

        // Клик вне любого открытого меню → закрыть
        if (!e.target.closest('.qd-dropdown-menu')) {
            document.querySelectorAll('.qd-dropdown.is-open').forEach(function (d) {
                d.classList.remove('is-open');
                const t = d.querySelector('.qd-dropdown-toggle');
                if (t) t.setAttribute('aria-expanded', 'false');
            });
        }
    });

    // Esc закрывает меню
    document.addEventListener('keydown', function (e) {
        if (e.key === 'Escape') {
            document.querySelectorAll('.qd-dropdown.is-open').forEach(function (d) {
                d.classList.remove('is-open');
                const t = d.querySelector('.qd-dropdown-toggle');
                if (t) t.setAttribute('aria-expanded', 'false');
            });
        }
    });
})();