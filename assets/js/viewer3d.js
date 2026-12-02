/* Interactive 3D model viewer for note pages.
 *
 * Inline (project.js writes this for  ![[model.glb|label]]  embeds):
 *   <div class="model-3d" data-src="folder/model.glb" data-label="..."></div>
 * Hero (project.js writes this when projects.json gives the project a "model"):
 *   <div class="model-3d" data-mode="hero" data-src="..."></div>  inside  <section class="model-hero">
 *   The wheel always scrolls the page, and scrolling turns the board while the note slides over it.
 *
 * Formats: .glb / .gltf (keeps colours; prepare KiCad exports with tools/pcb2glb.py) and .stl
 * (one colour, set with data-color; STL is treated as Z-up unless data-up="y").
 *
 * Three.js (from the import map in the page) is only downloaded once a viewer
 * comes near the screen, so pages without models pay nothing.
 */
(function () {
  var libs = null;
  function loadLibs() {
    return libs || (libs = Promise.all([
      import('three'),
      import('three/addons/controls/OrbitControls.js'),
      import('three/addons/loaders/GLTFLoader.js'),
      import('three/addons/loaders/STLLoader.js'),
      import('three/addons/environments/RoomEnvironment.js')
    ]));
  }

  var lazy = 'IntersectionObserver' in window
    ? new IntersectionObserver(function (entries) {
        entries.forEach(function (e) {
          if (e.isIntersecting) { lazy.unobserve(e.target); start(e.target); }
        });
      }, { rootMargin: '300px' })
    : null;

  window.init3DViewers = function (root) {
    [].forEach.call((root || document).querySelectorAll('.model-3d'), function (el) {
      if (el.dataset.ready) return;
      el.dataset.ready = '1';
      el.setAttribute('role', 'img');
      if (el.dataset.label) el.setAttribute('aria-label', el.dataset.label);
      el.insertAdjacentHTML('afterbegin', '<div class="m3d-status">// 3D model</div>');
      lazy ? lazy.observe(el) : start(el);
    });
  };

  function setStatus(el, text) {
    var s = el.querySelector('.m3d-status');
    if (s) s.textContent = text;
  }

  function start(el) {
    setStatus(el, '// loading 3D viewer…');
    loadLibs().then(function (m) {
      build(el, m[0], m[1].OrbitControls, m[2].GLTFLoader, m[3].STLLoader, m[4].RoomEnvironment);
    }).catch(function (err) {
      console.error('[viewer3d]', err);
      setStatus(el, '// could not load the 3D viewer');
    });
  }

  function build(el, THREE, OrbitControls, GLTFLoader, STLLoader, RoomEnvironment) {
    var hero = el.dataset.mode === 'hero';
    var renderer;
    try {
      renderer = new THREE.WebGLRenderer({ antialias: true, alpha: true });
    } catch (e) {
      setStatus(el, '// 3D needs WebGL, which this browser has turned off');
      return;
    }
    renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
    renderer.toneMapping = THREE.NeutralToneMapping || THREE.ACESFilmicToneMapping;
    renderer.domElement.style.opacity = '0';
    el.appendChild(renderer.domElement);

    var scene = new THREE.Scene();
    var pmrem = new THREE.PMREMGenerator(renderer);
    scene.environment = pmrem.fromScene(new RoomEnvironment(), 0.04).texture;
    pmrem.dispose();
    var sun = new THREE.DirectionalLight(0xffffff, 1.4);
    sun.position.set(1, 3, 2);
    scene.add(sun);
    var pivot = new THREE.Group(); // scroll turns this, OrbitControls moves the camera
    scene.add(pivot);

    var camera = new THREE.PerspectiveCamera(32, 1, 0.01, 100);
    var controls = new OrbitControls(camera, renderer.domElement);
    controls.enableDamping = true;
    controls.autoRotate = true;
    controls.autoRotateSpeed = hero ? 0.8 : 1.2;
    controls.enableZoom = false; // inline: switched on after a click, so the wheel still scrolls the page
    if (hero) renderer.domElement.style.touchAction = 'pan-y'; // vertical swipes scroll, sideways ones rotate
    var home = new THREE.Vector3();

    // ---- overlay: hint + reset / fullscreen buttons
    var hint = document.createElement('div');
    hint.className = 'm3d-hint';
    hint.textContent = hero ? 'drag to rotate' : 'drag: rotate · right-drag: pan · click, then scroll: zoom';
    var btns = document.createElement('div');
    btns.className = 'm3d-btns';
    btns.innerHTML = '<button type="button" data-act="reset" title="Reset view" aria-label="Reset view">⟲</button>' +
      (!hero && el.requestFullscreen ? '<button type="button" data-act="full" title="Fullscreen" aria-label="Fullscreen">⛶</button>' : '');
    el.appendChild(hint);
    el.appendChild(btns);

    btns.addEventListener('click', function (e) {
      var act = e.target.getAttribute('data-act');
      if (act === 'reset') {
        camera.position.copy(home);
        controls.target.set(0, 0, 0);
        controls.autoRotate = true;
      } else if (act === 'full') {
        if (document.fullscreenElement) document.exitFullscreen();
        else el.requestFullscreen();
      }
    });
    if (!hero) {
      renderer.domElement.addEventListener('pointerdown', function () { controls.enableZoom = true; });
      el.addEventListener('pointerleave', function () { if (!document.fullscreenElement) controls.enableZoom = false; });
      document.addEventListener('fullscreenchange', function () { controls.enableZoom = document.fullscreenElement === el; });
    }
    controls.addEventListener('start', function () {
      controls.autoRotate = false;
      hint.style.opacity = '0';
    });

    // ---- size: on wide screens the hero shifts the board right of the title; on narrow ones the
    // CSS already gives the board its own area above the text, so it stays centred there
    function resize() {
      var w = el.clientWidth, h = el.clientHeight;
      if (!w || !h) return;
      renderer.setSize(w, h, false);
      camera.aspect = w / h;
      if (hero && w > 900) camera.setViewOffset(w, h, -0.14 * w, 0.02 * h, w, h);
      else camera.clearViewOffset();
      camera.updateProjectionMatrix();
    }
    resize();
    if ('ResizeObserver' in window) new ResizeObserver(resize).observe(el);
    else window.addEventListener('resize', resize);

    // ---- render loop: paused while off screen, or (hero) once the note has covered it
    var onScreen = true, covered = false;
    function frame() { controls.update(); renderer.render(scene, camera); }
    function loop() { renderer.setAnimationLoop(onScreen && !covered ? frame : null); }
    if ('IntersectionObserver' in window) {
      new IntersectionObserver(function (es) { onScreen = es[0].isIntersecting; loop(); }).observe(el);
    }
    loop();

    if (hero) {
      var section = el.closest('.model-hero') || el;
      var onScroll = function () {
        var p = Math.min(Math.max(window.scrollY / (section.offsetHeight || window.innerHeight), 0), 1);
        pivot.rotation.y = p * 1.3;
        pivot.rotation.x = p * 0.45;
        var was = covered;
        covered = p > 0.995;
        if (was !== covered) loop();
      };
      window.addEventListener('scroll', onScroll, { passive: true });
      onScroll();
    }

    // ---- load the model, centre it and frame the camera on it
    function show(obj) {
      var box = new THREE.Box3().setFromObject(obj);
      var size = box.getSize(new THREE.Vector3());
      obj.position.sub(box.getCenter(new THREE.Vector3()));
      pivot.add(obj);

      var radius = size.length() / 2;
      var fit = Math.min(camera.aspect, 1); // narrow screens need the camera further back
      // A bounding sphere over-estimates a flat board, so the factor brings it closer to filling the frame.
      // (the hero on a phone gets more margin, so a wide board doesn't run off the sides)
      var factor = hero ? (el.clientWidth > 900 ? 0.8 : 0.9) : 0.7;
      var dist = factor * radius / Math.tan(THREE.MathUtils.degToRad(camera.fov / 2)) / fit;
      home.set(0.85, 0.75, 1).normalize().multiplyScalar(dist);
      camera.near = dist / 100;
      camera.far = dist * 20;
      camera.updateProjectionMatrix();
      camera.position.copy(home);
      controls.minDistance = radius * 0.4;
      controls.maxDistance = dist * 4;
      controls.update();

      el.querySelector('.m3d-status').remove();
      renderer.domElement.style.opacity = '1';
      el.classList.add('loaded');
    }

    function progress(e) {
      if (e.lengthComputable) setStatus(el, '// loading 3D model… ' + Math.round(e.loaded / e.total * 100) + '%');
    }

    function fail(err) {
      console.error('[viewer3d]', err);
      setStatus(el, '// could not load ' + decodeURIComponent(src.split('/').pop()));
    }

    var src = el.dataset.src || '';
    setStatus(el, '// loading 3D model…');
    if (/\.stl$/i.test(src)) {
      new STLLoader().load(src, function (geo) {
        if (!geo.attributes.normal) geo.computeVertexNormals();
        var mesh = new THREE.Mesh(geo, new THREE.MeshStandardMaterial({
          color: el.dataset.color || '#9aa7b0', metalness: 0.1, roughness: 0.55
        }));
        if (el.dataset.up !== 'y') mesh.rotation.x = -Math.PI / 2;
        var group = new THREE.Group();
        group.add(mesh);
        show(group);
      }, progress, fail);
    } else {
      new GLTFLoader().load(src, function (gltf) { show(gltf.scene); }, progress, fail);
    }
  }

  window.init3DViewers(document);
})();
