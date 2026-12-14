// static/javascript/quiz_attempt.js — таймер, защита от двойной отправки, предупреждение о пустых ответах.
// Таймер — только удобство. Реальное время проверяет сервер (quiz_services.finish_attempt).
(function () {
    var form = document.getElementById('quizForm');
    if (!form) return;

    var button = form.querySelector('[type="submit"]');
    var sending = false;

    function lock() {
        sending = true;
        if (button) {
            button.disabled = true;
            button.textContent = 'Отправка…';
        }
    }

    // сколько вопросов осталось без ответа
    function unansweredCount() {
        var count = 0;
        form.querySelectorAll('.qa-question').forEach(function (block) {
            var text = block.querySelector('textarea');
            var answered = text
                ? text.value.trim() !== ''
                : block.querySelector('input:checked') !== null;
            if (!answered) count++;
        });
        return count;
    }

    form.addEventListener('submit', function (event) {
        if (sending) {            // двойной клик
            event.preventDefault();
            return;
        }
        var empty = unansweredCount();
        if (empty > 0 && !confirm('Вопросов без ответа: ' + empty + '. Отправить всё равно?')) {
            event.preventDefault();
            return;
        }
        lock();
    });

    // ---- таймер ----
    var box = document.getElementById('timer');
    if (!box) return;

    var left = parseInt(box.dataset.seconds, 10);
    var out = document.getElementById('timer-value');
    if (isNaN(left)) return;

    function render() {
        var m = Math.floor(left / 60);
        var s = left % 60;
        out.textContent = String(m).padStart(2, '0') + ':' + String(s).padStart(2, '0');
        box.classList.toggle('is-urgent', left <= 60);
    }

    render();
    var tick = setInterval(function () {
        left -= 1;
        if (left <= 0) {
            left = 0;
            render();
            clearInterval(tick);
            if (!sending) {       // время вышло: отправляем то, что успели отметить
                lock();
                form.submit();
            }
            return;
        }
        render();
    }, 1000);
})();