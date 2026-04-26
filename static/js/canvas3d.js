// Campus Club — Performance-Optimized 2D Canvas Background
// Lightweight particles with FPS throttling, visibility API, and GPU compositing

(function () {
    'use strict';

    // Skip on auth pages (hero3d handles those)
    if (document.body.classList.contains('auth-body')) return;

    // Respect reduced motion
    if (window.matchMedia('(prefers-reduced-motion: reduce)').matches) return;

    const appBg = document.querySelector('.app-bg');
    if (!appBg) return;

    const canvas = document.createElement('canvas');
    canvas.id = 'cc-canvas-bg';
    canvas.setAttribute('aria-hidden', 'true');
    Object.assign(canvas.style, {
        position: 'fixed', inset: '0', width: '100%', height: '100%',
        zIndex: '0', pointerEvents: 'none',
        willChange: 'transform',           // GPU layer hint
        contain: 'strict',                  // layout containment
    });
    appBg.appendChild(canvas);

    const ctx = canvas.getContext('2d', { alpha: true, desynchronized: true });
    let W, H, dpr;
    let mouse = { x: -9999, y: -9999 };
    let particles = [];
    let orbs = [];
    let running = true;
    let lastFrame = 0;
    const TARGET_FPS = 30;          // Cap at 30fps for smooth + efficient
    const FRAME_BUDGET = 1000 / TARGET_FPS;

    function isDark() {
        return document.documentElement.getAttribute('data-theme') === 'dark';
    }

    function palette() {
        const dark = isDark();
        return {
            shapes: dark
                ? ['rgba(6,182,212,0.2)', 'rgba(139,92,246,0.18)', 'rgba(236,72,153,0.14)', 'rgba(5,150,105,0.16)', 'rgba(245,158,11,0.14)']
                : ['rgba(6,182,212,0.1)', 'rgba(139,92,246,0.08)', 'rgba(236,72,153,0.06)', 'rgba(5,150,105,0.08)', 'rgba(245,158,11,0.07)'],
            line: dark ? 'rgba(148,163,184,0.06)' : 'rgba(15,23,42,0.04)',
            orbColors: dark
                ? ['rgba(6,182,212,0.1)', 'rgba(139,92,246,0.08)', 'rgba(5,150,105,0.08)']
                : ['rgba(6,182,212,0.05)', 'rgba(139,92,246,0.04)', 'rgba(5,150,105,0.04)'],
        };
    }

    function resize() {
        dpr = Math.min(window.devicePixelRatio || 1, 1.5); // Cap at 1.5x for perf
        W = canvas.clientWidth;
        H = canvas.clientHeight;
        canvas.width = W * dpr;
        canvas.height = H * dpr;
        ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    }

    // Simple shape class — minimal allocations
    function Shape() {
        this.reset(true);
    }

    Shape.prototype.reset = function (initial) {
        this.x = Math.random() * W;
        this.y = initial ? Math.random() * H : -60;
        this.z = Math.random() * 400 + 100;
        this.vx = (Math.random() - 0.5) * 0.3;
        this.vy = Math.random() * 0.15 + 0.05;
        this.rotation = Math.random() * 6.28;
        this.rotSpeed = (Math.random() - 0.5) * 0.008;
        this.type = Math.floor(Math.random() * 4); // 0-hex, 1-diamond, 2-ring, 3-tri
        this.baseSize = Math.random() * 24 + 12;
        this.colorIdx = Math.floor(Math.random() * 5);
        this.phase = Math.random() * 6.28;
    };

    Shape.prototype.update = function (t) {
        this.x += this.vx + Math.sin(t * 0.0005 + this.phase) * 0.12;
        this.y += this.vy;
        this.rotation += this.rotSpeed;

        // Mouse repulsion (only if near)
        var dx = this.x - mouse.x;
        var dy = this.y - mouse.y;
        var distSq = dx * dx + dy * dy;
        if (distSq < 40000) { // 200px radius squared
            var dist = Math.sqrt(distSq);
            var force = (200 - dist) / 200 * 0.3;
            this.x += (dx / dist) * force;
            this.y += (dy / dist) * force;
        }

        if (this.y > H + 60 || this.x < -80 || this.x > W + 80) {
            this.reset(false);
        }
    };

    Shape.prototype.draw = function (colors) {
        var perspective = 300 / (300 + this.z);
        var size = this.baseSize * perspective;

        ctx.save();
        ctx.translate(this.x, this.y);
        ctx.rotate(this.rotation);
        ctx.globalAlpha = perspective * 0.7;

        var col = colors.shapes[this.colorIdx];
        ctx.fillStyle = col;
        ctx.strokeStyle = col;
        ctx.lineWidth = 1;

        switch (this.type) {
            case 0: // hex
                ctx.beginPath();
                for (var i = 0; i < 6; i++) {
                    var a = (Math.PI / 3) * i - Math.PI / 6;
                    i === 0 ? ctx.moveTo(Math.cos(a) * size, Math.sin(a) * size)
                            : ctx.lineTo(Math.cos(a) * size, Math.sin(a) * size);
                }
                ctx.closePath(); ctx.fill(); ctx.stroke();
                break;
            case 1: // diamond
                ctx.beginPath();
                ctx.moveTo(0, -size); ctx.lineTo(size * 0.6, 0);
                ctx.lineTo(0, size); ctx.lineTo(-size * 0.6, 0);
                ctx.closePath(); ctx.fill();
                break;
            case 2: // ring
                ctx.beginPath();
                ctx.arc(0, 0, size, 0, 6.28);
                ctx.stroke();
                break;
            case 3: // triangle
                ctx.beginPath();
                ctx.moveTo(0, -size); ctx.lineTo(size * 0.87, size * 0.5);
                ctx.lineTo(-size * 0.87, size * 0.5);
                ctx.closePath(); ctx.fill();
                break;
        }
        ctx.restore();
    };

    // Lightweight orb
    function Orb(i) {
        this.x = Math.random() * W;
        this.y = Math.random() * H;
        this.r = Math.random() * 200 + 100;
        this.vx = (Math.random() - 0.5) * 0.15;
        this.vy = (Math.random() - 0.5) * 0.12;
        this.phase = Math.random() * 6.28;
        this.ci = i % 3;
    }

    Orb.prototype.update = function (t) {
        this.x += this.vx + Math.sin(t * 0.0003 + this.phase) * 0.25;
        this.y += this.vy + Math.cos(t * 0.0002 + this.phase) * 0.2;
        if (this.x < -this.r) this.x = W + this.r;
        if (this.x > W + this.r) this.x = -this.r;
        if (this.y < -this.r) this.y = H + this.r;
        if (this.y > H + this.r) this.y = -this.r;
    };

    Orb.prototype.draw = function (colors) {
        var grad = ctx.createRadialGradient(this.x, this.y, 0, this.x, this.y, this.r);
        grad.addColorStop(0, colors.orbColors[this.ci]);
        grad.addColorStop(1, 'transparent');
        ctx.fillStyle = grad;
        ctx.beginPath();
        ctx.arc(this.x, this.y, this.r, 0, 6.28);
        ctx.fill();
    };

    function init() {
        resize();
        particles = [];
        orbs = [];
        // Adaptive particle count based on screen size — way fewer particles
        var count = Math.min(Math.floor((W * H) / 35000), 25);
        for (var i = 0; i < count; i++) particles.push(new Shape());
        for (var j = 0; j < 3; j++) orbs.push(new Orb(j));
    }

    function frame(now) {
        if (!running) return;
        requestAnimationFrame(frame);

        // FPS throttle — skip frame if too soon
        if (now - lastFrame < FRAME_BUDGET) return;
        lastFrame = now;

        ctx.clearRect(0, 0, W, H);
        var colors = palette();
        var t = now;

        // Draw orbs first (background)
        for (var i = 0; i < orbs.length; i++) {
            orbs[i].update(t);
            orbs[i].draw(colors);
        }

        // Draw connection lines (only nearby pairs, limit checks)
        ctx.strokeStyle = colors.line;
        ctx.lineWidth = 0.6;
        for (var a = 0; a < particles.length; a++) {
            for (var b = a + 1; b < particles.length; b++) {
                var dx = particles[a].x - particles[b].x;
                var dy = particles[a].y - particles[b].y;
                var distSq = dx * dx + dy * dy;
                if (distSq < 30000) { // ~173px
                    var alpha = (1 - Math.sqrt(distSq) / 173) * 0.15;
                    ctx.globalAlpha = alpha;
                    ctx.beginPath();
                    ctx.moveTo(particles[a].x, particles[a].y);
                    ctx.lineTo(particles[b].x, particles[b].y);
                    ctx.stroke();
                }
            }
        }
        ctx.globalAlpha = 1;

        // Draw particles
        for (var p = 0; p < particles.length; p++) {
            particles[p].update(t);
            particles[p].draw(colors);
        }
    }

    // Visibility API — pause when tab is hidden
    document.addEventListener('visibilitychange', function () {
        if (document.hidden) {
            running = false;
        } else {
            running = true;
            lastFrame = performance.now();
            requestAnimationFrame(frame);
        }
    });

    // Throttled resize
    var resizeTimer;
    window.addEventListener('resize', function () {
        clearTimeout(resizeTimer);
        resizeTimer = setTimeout(function () { resize(); init(); }, 200);
    });

    // Throttled mouse (update every 50ms max)
    var mouseTimer;
    document.addEventListener('mousemove', function (e) {
        if (mouseTimer) return;
        mouseTimer = setTimeout(function () { mouseTimer = null; }, 50);
        mouse.x = e.clientX;
        mouse.y = e.clientY;
    }, { passive: true });

    document.addEventListener('mouseleave', function () {
        mouse.x = -9999; mouse.y = -9999;
    });

    init();
    requestAnimationFrame(frame);
})();
