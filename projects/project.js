(function () {
  function esc(s) {
    return String(s).replace(/[&<>"']/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
    });
  }

  function encodePath(folder, file) {
    return folder.split('/').map(encodeURIComponent).join('/') + '/' + encodeURIComponent(file);
  }

  // Same Obsidian-style image embed as courses/course.js:
  //   ![[image.png]]      -> ![image.png](<folder>/image.png)
  //   ![[image.png|alt]]  -> ![alt](<folder>/image.png)
  // 3D models (.glb/.gltf/.stl) become an interactive viewer (assets/js/viewer3d.js):
  //   ![[board.glb|label]] -> <div class="model-3d" data-src="<folder>/board.glb">
  function preprocessObsidian(md, folder) {
    return md.replace(/!\[\[([^\]|]+)(?:\|([^\]]+))?\]\]/g, function (_, file, alias) {
      var alt = alias || file;
      if (/\.(glb|gltf|stl)$/i.test(file.trim())) {
        return '<div class="model-3d" data-src="' + esc(encodePath(folder, file.trim())) +
          '" data-label="' + esc(alt) + '"></div>';
      }
      return '![' + alt + '](' + encodePath(folder, file.trim()) + ')';
    });
  }

  function buildToc() {
    var tocEl = document.getElementById('note-toc');
    var headings = [].slice.call(bodyEl.querySelectorAll('h2'));
    if (!tocEl || !headings.length) return;
    headings.forEach(function (h, i) { h.id = 'heading-' + i; });
    tocEl.innerHTML = headings.map(function (h, i) {
      return '<a href="#heading-' + i + '">' + esc(h.textContent) + '</a>';
    }).join('') + '<div class="toc-pill"></div>';
    tocEl.classList.add('ready');
    window.initTocScrollspy('.note-body');
  }

  // Optional per-project hero.json, sibling to the .md file. Each top-level key
  // becomes a block: an object value renders as a key/value table (e.g.
  // "Publication": {"Venue": "...", "Pages": "..."}), an array value renders
  // as a tag cluster (e.g. "Tools & Process": ["ASAP7 PDK", "Cadence Virtuoso"]).
  // No hero.json in the folder -> no hero section at all.
  function renderHero(hero) {
    return Object.keys(hero).map(function (key) {
      var val = hero[key];
      var body = Array.isArray(val)
        ? '<div class="hero-tags">' + val.map(function (v) { return '<span>' + esc(v) + '</span>'; }).join('') + '</div>'
        : '<div class="hero-table">' + Object.keys(val).map(function (k) {
            return '<div class="hero-row"><span class="hero-key">' + esc(k) + '</span><span class="hero-val">' + esc(val[k]) + '</span></div>';
          }).join('') + '</div>';
      return '<div class="hero-block"><div class="hero-block-label">' + esc(key) + '</div>' + body + '</div>';
    }).join('');
  }

  function loadHero(folder) {
    var heroEl = document.getElementById('note-hero');
    if (!heroEl) return;
    fetch(encodePath(folder, 'hero.json'))
      .then(function (r) { if (!r.ok) throw 0; return r.json(); })
      .then(function (hero) {
        heroEl.innerHTML = renderHero(hero);
        document.getElementById('note-layout').classList.add('has-hero');
        document.getElementById('note-header').classList.add('has-hero');
        var tocEl = document.getElementById('note-toc');
        if (tocEl) tocEl.classList.add('has-hero');
      })
      .catch(function () { /* no hero.json for this project — stay single column */ });
  }

  // Full-screen 3D hero for a project with "model" in projects.json (a .glb in its folder).
  // The note sits on .note-sheet, which slides up over the model. --p runs 0 -> 1 over the
  // first screen of scrolling and drives the hero fade in course-note.css.
  function renderModelHero(project, folder) {
    var heroEl = document.getElementById('model-hero');
    if (!heroEl) return false;
    heroEl.innerHTML =
      '<div class="model-3d" data-mode="hero" data-src="' + esc(encodePath(folder, project.model)) +
        '" data-label="' + esc('3D model of the ' + project.title) + '"></div>' +
      '<div class="mh-text">' +
        (project.category ? '<div class="mh-cat mh-' + esc(project.catColor || 'green') + '">' + esc(project.category) + '</div>' : '') +
        '<div class="mh-title">' + esc(project.title) + '</div>' +
        (project.description ? '<p class="mh-desc">' + esc(project.description) + '</p>' : '') +
      '</div>' +
      '<button type="button" class="mh-scroll" aria-label="Scroll down to the project notes">' +
        '<span class="mh-mouse"></span><span>Scroll down</span></button>';
    heroEl.hidden = false;
    document.body.classList.add('has-model-hero');

    // The nav is one row on desktop but wraps on phones; the hero fills exactly what's left.
    var nav = document.querySelector('.nav-bar');
    function fitNav() { heroEl.style.setProperty('--nav-h', (nav ? nav.offsetHeight : 64) + 'px'); }
    fitNav();
    window.addEventListener('resize', fitNav);

    heroEl.querySelector('.mh-scroll').addEventListener('click', function () {
      window.scrollTo({ top: heroEl.offsetHeight, behavior: 'smooth' });
    });
    var queued = false;
    function update() {
      queued = false;
      var p = Math.min(Math.max(window.scrollY / (heroEl.offsetHeight || window.innerHeight), 0), 1);
      heroEl.style.setProperty('--p', p.toFixed(4));
      document.body.classList.toggle('hero-passed', p > 0.85); // sticky sidebars wait for the sheet
    }
    window.addEventListener('scroll', function () {
      if (!queued) { queued = true; requestAnimationFrame(update); }
    }, { passive: true });
    update();
    if (window.init3DViewers) window.init3DViewers(heroEl);
    return true;
  }

  // Fade-up of the header and each block of the note as it scrolls into view (hero pages only).
  function revealOnScroll() {
    if (!('IntersectionObserver' in window) || window.matchMedia('(prefers-reduced-motion: reduce)').matches) return;
    var io = new IntersectionObserver(function (entries) {
      entries.forEach(function (e) {
        if (e.isIntersecting) { e.target.classList.add('in'); io.unobserve(e.target); }
      });
    }, { rootMargin: '0px 0px -6% 0px' });
    [document.getElementById('note-header')].concat([].slice.call(bodyEl.children)).forEach(function (n) {
      if (!n) return;
      n.classList.add('reveal');
      io.observe(n);
    });
  }

  var params = new URLSearchParams(window.location.search);
  var slug = params.get('slug');
  var bodyEl = document.getElementById('note-body');
  var titleEl = document.getElementById('note-title');

  if (!slug) {
    titleEl.textContent = 'Project not found';
    bodyEl.innerHTML = '<p class="note-empty">No project specified. <a href="/projects/">Back to projects.</a></p>';
    return;
  }

  fetch('projects.json')
    .then(function (r) { return r.json(); })
    .then(function (projects) {
      var project = projects[slug];
      if (!project) {
        titleEl.textContent = 'Project not found';
        bodyEl.innerHTML = '<p class="note-empty">No project matches "' + esc(slug) + '". <a href="/projects/">Back to projects.</a></p>';
        return;
      }

      document.getElementById('page-title').textContent = project.title + ' | Gaurav Kumar Mishra';
      titleEl.textContent = project.title;

      var modelHero = project.model ? renderModelHero(project, slug) : false;
      loadHero(slug);

      var path = encodePath(slug, slug + '.md');
      fetch(path)
        .then(function (r) {
          if (!r.ok) throw new Error('HTTP ' + r.status);
          return r.text();
        })
        .then(function (md) {
          bodyEl.innerHTML = window.marked.parse(preprocessObsidian(md, slug));
          buildToc();
          if (window.init3DViewers) window.init3DViewers(bodyEl);
          if (modelHero) revealOnScroll();
        })
        .catch(function (err) {
          bodyEl.innerHTML = '<p class="note-empty">Could not load notes (' + esc(err.message) + ').</p>';
        });
    })
    .catch(function (err) {
      titleEl.textContent = 'Error';
      bodyEl.innerHTML = '<p class="note-empty">Could not load projects.json (' + esc(err.message) + ').</p>';
    });
})();
