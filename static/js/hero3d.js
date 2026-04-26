// Campus Club — Optimized Three.js Hero Scene (ES Module)
// Performance: reduced geometry, throttled FPS, visibility pause, fewer particles
// Mobile: completely skipped on ≤768px (CSS orbs provide the background instead)
import * as THREE from 'three';

(function () {
    'use strict';

    if (!document.body.classList.contains('auth-body')) return;

    // Skip Three.js on mobile — too heavy, CSS orbs handle background
    const isMobile = window.innerWidth <= 768 || ('ontouchstart' in window && window.innerWidth < 1024);
    if (isMobile) return;

    const container = document.getElementById('heroCanvas');
    if (!container) return;

    const width = container.clientWidth;
    const height = container.clientHeight;

    // ---- Renderer (performance settings) ----
    const renderer = new THREE.WebGLRenderer({
        antialias: false,            // Disable AA for speed
        alpha: true,
        powerPreference: 'high-performance',
        stencil: false,              // Not needed
        depth: true,
    });
    renderer.setPixelRatio(Math.min(window.devicePixelRatio, 1.5)); // Cap DPR
    renderer.setSize(width, height);
    renderer.setClearColor(0x000000, 0);
    renderer.toneMapping = THREE.ACESFilmicToneMapping;
    renderer.toneMappingExposure = 1.15;
    container.appendChild(renderer.domElement);

    // GPU compositing hint
    renderer.domElement.style.willChange = 'transform';
    renderer.domElement.style.contain = 'strict';

    const scene = new THREE.Scene();
    scene.fog = new THREE.FogExp2(0x030303, 0.045);

    const camera = new THREE.PerspectiveCamera(52, width / height, 0.1, 80); // Reduced far plane
    camera.position.set(0, 0, 9);

    // ---- Lights (fewer, simpler) ----
    scene.add(new THREE.AmbientLight(0xffffff, 0.3));
    const l1 = new THREE.PointLight(0xd4af37, 2.5, 30); l1.position.set(4, 3, 5); scene.add(l1);
    const l2 = new THREE.PointLight(0x10b981, 1.5, 30); l2.position.set(-6, -2, 3); scene.add(l2);

    const U = {
        uTime: { value: 0 },
        uColorA: { value: new THREE.Color('#f6d47a') },
        uColorB: { value: new THREE.Color('#d4af37') },
        uColorC: { value: new THREE.Color('#10b981') },
    };

    // =========================================================
    // 1. STARFIELD (reduced count)
    // =========================================================
    const STARS = 600; // Was 1400
    const sPos = new Float32Array(STARS * 3);
    const sSize = new Float32Array(STARS);
    for (let i = 0; i < STARS; i++) {
        const r = 20 + Math.random() * 18;
        const th = Math.random() * Math.PI * 2;
        const ph = Math.acos(2 * Math.random() - 1);
        sPos[i * 3] = r * Math.sin(ph) * Math.cos(th);
        sPos[i * 3 + 1] = r * Math.sin(ph) * Math.sin(th);
        sPos[i * 3 + 2] = r * Math.cos(ph);
        sSize[i] = Math.random() < 0.1 ? 2.0 : 0.8;
    }
    const starGeo = new THREE.BufferGeometry();
    starGeo.setAttribute('position', new THREE.BufferAttribute(sPos, 3));
    starGeo.setAttribute('aSize', new THREE.BufferAttribute(sSize, 1));
    const prVal = { value: renderer.getPixelRatio() };
    const starMat = new THREE.ShaderMaterial({
        transparent: true, depthWrite: false, blending: THREE.AdditiveBlending,
        uniforms: { uTime: U.uTime, uPR: prVal },
        vertexShader: `
            uniform float uTime; uniform float uPR;
            attribute float aSize; varying float vT;
            void main(){
                vec4 mv = modelViewMatrix * vec4(position,1.0);
                gl_Position = projectionMatrix * mv;
                float tw = 0.6 + 0.4 * sin(uTime*1.2 + position.x*5.0 + position.y*3.0);
                vT = tw;
                gl_PointSize = aSize * 2.0 * uPR * (35.0 / -mv.z) * tw;
            }`,
        fragmentShader: `
            varying float vT;
            void main(){
                float d = length(gl_PointCoord - 0.5);
                float a = smoothstep(0.5, 0.0, d);
                gl_FragColor = vec4(mix(vec3(0.96,0.85,0.48), vec3(1.0), 0.3), a * vT * 0.85);
            }`,
    });
    scene.add(new THREE.Points(starGeo, starMat));

    // =========================================================
    // 2. CENTRAL BEACON (lower detail)
    // =========================================================
    const beaconGeo = new THREE.IcosahedronGeometry(1.1, 2); // Was detail 3
    const beaconMat = new THREE.ShaderMaterial({
        transparent: true,
        uniforms: { uTime: U.uTime, uA: U.uColorA, uB: U.uColorB, uC: U.uColorC },
        vertexShader: `
            varying vec3 vN; varying vec3 vV; varying vec3 vP;
            void main(){
                vec4 mv = modelViewMatrix * vec4(position,1.0);
                vN = normalize(normalMatrix * normal);
                vV = normalize(-mv.xyz); vP = position;
                gl_Position = projectionMatrix * mv;
            }`,
        fragmentShader: `
            uniform float uTime; uniform vec3 uA; uniform vec3 uB; uniform vec3 uC;
            varying vec3 vN; varying vec3 vV; varying vec3 vP;
            void main(){
                float fres = pow(1.0 - max(dot(vN,vV), 0.0), 2.2);
                float bands = 0.5 + 0.5 * sin(vP.y * 6.0 + uTime * 1.2);
                vec3 base = mix(uB, uA, bands);
                vec3 col  = mix(base, uC, fres * 0.55) + fres * uA * 1.2;
                gl_FragColor = vec4(col, 0.85 + fres * 0.15);
            }`,
    });
    const beacon = new THREE.Mesh(beaconGeo, beaconMat);
    scene.add(beacon);

    // Halo ring (simpler)
    const haloGeo = new THREE.RingGeometry(1.6, 2.1, 32, 1); // Was 64 segments
    const haloMat = new THREE.ShaderMaterial({
        transparent: true, depthWrite: false, side: THREE.DoubleSide,
        blending: THREE.AdditiveBlending,
        uniforms: { uTime: U.uTime, uColor: U.uColorA },
        vertexShader: `varying vec2 vUv; void main(){ vUv = uv;
            gl_Position = projectionMatrix * modelViewMatrix * vec4(position,1.0); }`,
        fragmentShader: `
            uniform float uTime; uniform vec3 uColor; varying vec2 vUv;
            void main(){
                float r = length(vUv-0.5)*2.0;
                float ring = smoothstep(1.0, 0.5, abs(r - 0.55) * 6.0);
                float pulse = 0.6 + 0.4 * sin(uTime * 1.4);
                gl_FragColor = vec4(uColor, ring * 0.3 * pulse);
            }`,
    });
    const halo = new THREE.Mesh(haloGeo, haloMat);
    halo.rotation.x = Math.PI / 2.1;
    scene.add(halo);

    // =========================================================
    // 3. ORBITING GEMS (reduced count, shared geometry)
    // =========================================================
    const GEMS = 14; // Was 22
    const gemGeo = new THREE.IcosahedronGeometry(0.12, 0); // Was detail 1
    const matGold = new THREE.MeshStandardMaterial({ color: 0xd4af37, emissive: 0xd4af37, emissiveIntensity: 0.8, metalness: 0.9, roughness: 0.3 });
    const matEmerald = new THREE.MeshStandardMaterial({ color: 0x10b981, emissive: 0x10b981, emissiveIntensity: 0.65, metalness: 0.9, roughness: 0.3 });
    const gems = [];
    for (let i = 0; i < GEMS; i++) {
        const m = new THREE.Mesh(gemGeo, Math.random() < 0.3 ? matEmerald : matGold);
        m.scale.setScalar(0.7 + Math.random() * 1.4);
        scene.add(m);
        gems.push({
            mesh: m,
            orbit: 2.6 + Math.random() * 2.4,
            speed: 0.15 + Math.random() * 0.2,
            phase: Math.random() * Math.PI * 2,
            tiltX: (Math.random() - 0.5) * 0.7,
            tiltZ: (Math.random() - 0.5) * 0.5,
        });
    }

    // =========================================================
    // 4. DUST (heavily reduced)
    // =========================================================
    const DUST = 400; // Was 1000
    const dPos = new Float32Array(DUST * 3);
    const dSeed = new Float32Array(DUST);
    for (let i = 0; i < DUST; i++) {
        const r = 3 + Math.random() * 10;
        const th = Math.random() * Math.PI * 2;
        const ph = Math.acos(2 * Math.random() - 1);
        dPos[i * 3] = r * Math.sin(ph) * Math.cos(th);
        dPos[i * 3 + 1] = r * Math.sin(ph) * Math.sin(th);
        dPos[i * 3 + 2] = r * Math.cos(ph);
        dSeed[i] = Math.random();
    }
    const dustGeo = new THREE.BufferGeometry();
    dustGeo.setAttribute('position', new THREE.BufferAttribute(dPos, 3));
    dustGeo.setAttribute('aSeed', new THREE.BufferAttribute(dSeed, 1));
    const dustMat = new THREE.ShaderMaterial({
        transparent: true, depthWrite: false, blending: THREE.AdditiveBlending,
        uniforms: { uTime: U.uTime, uPR: prVal, uA: U.uColorA, uC: U.uColorC },
        vertexShader: `
            uniform float uTime; uniform float uPR;
            attribute float aSeed; varying float vS;
            void main(){
                vS = aSeed;
                vec3 p = position;
                float sw = uTime * (0.2 + aSeed * 0.3);
                float s = sin(sw), c = cos(sw);
                p.x = position.x * c - position.z * s;
                p.z = position.x * s + position.z * c;
                p.y += sin(uTime * 0.5 + aSeed * 6.28) * 0.12;
                vec4 mv = modelViewMatrix * vec4(p, 1.0);
                gl_Position = projectionMatrix * mv;
                gl_PointSize = (1.2 + aSeed * 2.8) * uPR * (28.0 / -mv.z);
            }`,
        fragmentShader: `
            uniform vec3 uA; uniform vec3 uC; varying float vS;
            void main(){
                float d = length(gl_PointCoord - 0.5);
                float a = smoothstep(0.5, 0.0, d);
                vec3 col = mix(uA, uC, step(0.75, vS));
                gl_FragColor = vec4(col, a * 0.75);
            }`,
    });
    scene.add(new THREE.Points(dustGeo, dustMat));

    // =========================================================
    // 5. GOLDEN THREADS
    // =========================================================
    const MAX = GEMS * 3;
    const linkPos = new Float32Array(MAX * 6);
    const linkGeo = new THREE.BufferGeometry();
    const linkAttr = new THREE.BufferAttribute(linkPos, 3);
    linkAttr.setUsage(THREE.DynamicDrawUsage);
    linkGeo.setAttribute('position', linkAttr);
    const linkMat = new THREE.LineBasicMaterial({
        color: 0xd4af37, transparent: true, opacity: 0.2,
        depthWrite: false, blending: THREE.AdditiveBlending,
    });
    const links = new THREE.LineSegments(linkGeo, linkMat);
    scene.add(links);

    // =========================================================
    // INTERACTION (throttled)
    // =========================================================
    const mouse = { x: 0, y: 0, tx: 0, ty: 0 };
    let mouseThrottle;
    window.addEventListener('mousemove', function (e) {
        if (mouseThrottle) return;
        mouseThrottle = setTimeout(function () { mouseThrottle = null; }, 60);
        mouse.tx = (e.clientX / window.innerWidth - 0.5) * 2;
        mouse.ty = (e.clientY / window.innerHeight - 0.5) * 2;
    }, { passive: true });

    // =========================================================
    // ANIMATION LOOP (FPS capped)
    // =========================================================
    const clock = new THREE.Clock();
    const A = new THREE.Vector3(), B = new THREE.Vector3();
    let raf = 0;
    let active = true;
    let lastRender = 0;
    const FPS_CAP = 1000 / 30; // 30fps cap

    function animate(now) {
        raf = requestAnimationFrame(animate);
        if (!active) return;

        // FPS throttle
        if (now - lastRender < FPS_CAP) return;
        lastRender = now;

        const t = clock.getElapsedTime();
        U.uTime.value = t;

        beacon.rotation.y = t * 0.15;
        beacon.rotation.x = Math.sin(t * 0.25) * 0.15;
        beacon.scale.setScalar(1 + Math.sin(t * 1.2) * 0.015);
        halo.rotation.z = t * 0.08;

        for (let i = 0; i < gems.length; i++) {
            const g = gems[i];
            const a = t * g.speed + g.phase;
            g.mesh.position.set(
                Math.cos(a) * g.orbit,
                Math.sin(a * 0.8) * g.orbit * g.tiltX + Math.cos(a) * g.tiltZ,
                Math.sin(a) * g.orbit
            );
            g.mesh.rotation.x = t * 0.4;
            g.mesh.rotation.y = t * 0.3 + i;
        }

        // Dynamic links
        let li = 0;
        const R = 2.3;
        for (let i = 0; i < gems.length && li < MAX; i++) {
            A.copy(gems[i].mesh.position);
            for (let j = i + 1; j < gems.length && li < MAX; j++) {
                B.copy(gems[j].mesh.position);
                if (A.distanceTo(B) < R) {
                    const o = li * 6;
                    linkPos[o] = A.x; linkPos[o + 1] = A.y; linkPos[o + 2] = A.z;
                    linkPos[o + 3] = B.x; linkPos[o + 4] = B.y; linkPos[o + 5] = B.z;
                    li++;
                }
            }
        }
        for (let k = li * 6; k < MAX * 6; k++) linkPos[k] = 0;
        linkAttr.needsUpdate = true;
        linkGeo.setDrawRange(0, li * 2);

        // Smooth mouse parallax
        mouse.x += (mouse.tx - mouse.x) * 0.03;
        mouse.y += (mouse.ty - mouse.y) * 0.03;
        camera.position.x = mouse.x * 0.6;
        camera.position.y = -mouse.y * 0.5;
        camera.position.z = 9;
        camera.lookAt(0, 0, 0);

        renderer.render(scene, camera);
    }
    animate(0);

    // Visibility API — pause when tab hidden
    document.addEventListener('visibilitychange', function () {
        active = !document.hidden;
        if (active) {
            clock.start();
            lastRender = performance.now();
        }
    });

    // Throttled resize
    let resizeTimer;
    window.addEventListener('resize', function () {
        clearTimeout(resizeTimer);
        resizeTimer = setTimeout(function () {
            const w = container.clientWidth, h = container.clientHeight;
            camera.aspect = w / h;
            camera.updateProjectionMatrix();
            renderer.setSize(w, h);
        }, 250);
    });
})();
