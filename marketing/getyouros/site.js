(function () {
  "use strict";

  // Mobile navigation toggle
  var menuBtn = document.querySelector("[data-menu-toggle]");
  var mobileNav = document.querySelector("[data-mobile-nav]");
  if (menuBtn && mobileNav) {
    menuBtn.addEventListener("click", function () {
      var open = mobileNav.classList.toggle("is-open");
      menuBtn.setAttribute("aria-expanded", String(open));
    });
  }

  // Accessible tab groups (app preview and OS install switcher)
  document.querySelectorAll("[data-tabs]").forEach(function (group) {
    var tabs = Array.prototype.slice.call(group.querySelectorAll('[role="tab"]'));
    var panels = Array.prototype.slice.call(group.querySelectorAll('[role="tabpanel"]'));

    function activate(tab) {
      var targetId = tab.getAttribute("aria-controls");
      tabs.forEach(function (t) {
        var selected = t === tab;
        t.setAttribute("aria-selected", String(selected));
        t.setAttribute("tabindex", selected ? "0" : "-1");
      });
      panels.forEach(function (p) {
        p.hidden = p.id !== targetId;
      });
    }

    tabs.forEach(function (tab, idx) {
      tab.addEventListener("click", function () {
        activate(tab);
      });
      tab.addEventListener("keydown", function (e) {
        var nextIdx = null;
        if (e.key === "ArrowRight") nextIdx = (idx + 1) % tabs.length;
        else if (e.key === "ArrowLeft") nextIdx = (idx - 1 + tabs.length) % tabs.length;
        else if (e.key === "Home") nextIdx = 0;
        else if (e.key === "End") nextIdx = tabs.length - 1;
        if (nextIdx !== null) {
          e.preventDefault();
          activate(tabs[nextIdx]);
          tabs[nextIdx].focus();
        }
      });
    });
  });

  // Copy buttons for terminal commands
  document.querySelectorAll("[data-copy-target]").forEach(function (btn) {
    var defaultLabel = btn.textContent.trim();
    btn.addEventListener("click", function () {
      var selector = btn.getAttribute("data-copy-target");
      var el = selector ? document.querySelector(selector) : null;
      if (!el) return;
      var text = el.textContent.trim();

      function markCopied() {
        btn.textContent = "Copied";
        btn.classList.add("is-copied");
        window.setTimeout(function () {
          btn.textContent = defaultLabel;
          btn.classList.remove("is-copied");
        }, 1800);
      }

      if (navigator.clipboard && navigator.clipboard.writeText) {
        navigator.clipboard.writeText(text).then(markCopied).catch(function () {
          fallbackCopy(text, markCopied);
        });
      } else {
        fallbackCopy(text, markCopied);
      }
    });
  });

  function fallbackCopy(text, done) {
    var ta = document.createElement("textarea");
    ta.value = text;
    ta.setAttribute("readonly", "");
    ta.style.position = "fixed";
    ta.style.left = "-9999px";
    document.body.appendChild(ta);
    ta.select();
    try {
      document.execCommand("copy");
      done();
    } catch (_) {
      // Ignore clipboard failures in restricted environments
    }
    document.body.removeChild(ta);
  }

  // Accessible tap-to-zoom lightbox for showcase screenshots
  var showcaseFrames = document.querySelectorAll(".showcase-frame");
  if (showcaseFrames.length > 0) {
    var lightbox = document.createElement("div");
    lightbox.className = "lightbox";
    lightbox.setAttribute("role", "dialog");
    lightbox.setAttribute("aria-modal", "true");
    lightbox.setAttribute("aria-label", "Enlarged screenshot");
    lightbox.hidden = true;

    var bar = document.createElement("div");
    bar.className = "lightbox-bar";

    var captionEl = document.createElement("p");
    captionEl.className = "lightbox-caption";

    var controls = document.createElement("div");
    controls.className = "lightbox-controls";

    var zoomBtn = document.createElement("button");
    zoomBtn.type = "button";
    zoomBtn.className = "lightbox-btn lightbox-zoom";
    zoomBtn.setAttribute("aria-pressed", "false");
    zoomBtn.textContent = "Zoom 100%";

    var closeBtn = document.createElement("button");
    closeBtn.type = "button";
    closeBtn.className = "lightbox-btn lightbox-close";
    closeBtn.setAttribute("aria-label", "Close enlarged screenshot");
    closeBtn.textContent = "Close";

    controls.appendChild(zoomBtn);
    controls.appendChild(closeBtn);
    bar.appendChild(captionEl);
    bar.appendChild(controls);

    var stage = document.createElement("div");
    stage.className = "lightbox-stage";

    var lightboxImg = document.createElement("img");
    lightboxImg.className = "lightbox-img";
    lightboxImg.alt = "";
    stage.appendChild(lightboxImg);

    lightbox.appendChild(bar);
    lightbox.appendChild(stage);
    document.body.appendChild(lightbox);

    var isZoomed = false;
    var lastFocused = null;

    function setZoomed(next) {
      isZoomed = Boolean(next);
      lightbox.classList.toggle("is-zoomed", isZoomed);
      zoomBtn.setAttribute("aria-pressed", String(isZoomed));
      zoomBtn.textContent = isZoomed ? "Fit screen" : "Zoom 100%";
    }

    function resolveShowcaseSrc(img) {
      if (img.currentSrc) return img.currentSrc;
      var picture = img.parentElement;
      if (picture && picture.tagName === "PICTURE") {
        var sources = picture.querySelectorAll("source[srcset]");
        for (var i = 0; i < sources.length; i++) {
          var media = sources[i].getAttribute("media");
          if (!media || (window.matchMedia && window.matchMedia(media).matches)) {
            var srcset = sources[i].getAttribute("srcset");
            if (srcset) return srcset.split(",")[0].trim().split(/\s+/)[0];
          }
        }
      }
      return img.getAttribute("src") || "";
    }

    function openLightbox(img) {
      var src = resolveShowcaseSrc(img);
      if (!src) return;
      var alt = img.getAttribute("alt") || "Enlarged screenshot";
      var panel = img.closest ? img.closest(".tab-panel") : null;
      var siblingCaption = panel ? panel.querySelector(".showcase-caption") : null;
      captionEl.textContent = siblingCaption ? siblingCaption.textContent.trim() : alt;
      lightboxImg.src = src;
      lightboxImg.alt = alt;
      setZoomed(false);
      stage.scrollTop = 0;
      stage.scrollLeft = 0;
      lastFocused = document.activeElement;
      lightbox.hidden = false;
      document.body.classList.add("lightbox-open");
      closeBtn.focus();
    }

    function closeLightbox() {
      if (lightbox.hidden) return;
      lightbox.hidden = true;
      document.body.classList.remove("lightbox-open");
      setZoomed(false);
      if (lastFocused && typeof lastFocused.focus === "function") {
        lastFocused.focus();
      }
      lastFocused = null;
    }

    closeBtn.addEventListener("click", closeLightbox);
    zoomBtn.addEventListener("click", function () {
      setZoomed(!isZoomed);
    });
    lightboxImg.addEventListener("click", function () {
      setZoomed(!isZoomed);
    });
    stage.addEventListener("click", function (e) {
      if (e.target === stage) closeLightbox();
    });
    lightbox.addEventListener("click", function (e) {
      if (e.target === lightbox) closeLightbox();
    });

    document.addEventListener("keydown", function (e) {
      if (lightbox.hidden) return;
      if (e.key === "Escape") {
        e.preventDefault();
        closeLightbox();
      } else if (e.key === "Tab") {
        var focusables = [zoomBtn, closeBtn];
        var activeIdx = focusables.indexOf(document.activeElement);
        e.preventDefault();
        if (e.shiftKey) {
          focusables[(activeIdx <= 0 ? focusables.length : activeIdx) - 1].focus();
        } else {
          focusables[(activeIdx + 1) % focusables.length].focus();
        }
      }
    });

    showcaseFrames.forEach(function (frame) {
      var img = frame.querySelector("img");
      if (!img) return;

      img.addEventListener("click", function () {
        openLightbox(img);
      });

      if (!frame.querySelector(".showcase-zoom-bar")) {
        var zoomBar = document.createElement("div");
        zoomBar.className = "showcase-zoom-bar";

        var hintBtn = document.createElement("button");
        hintBtn.type = "button";
        hintBtn.className = "showcase-zoom-hint";
        hintBtn.setAttribute("aria-label", "Enlarge screenshot");
        hintBtn.innerHTML =
          '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">' +
          '<circle cx="11" cy="11" r="7"/>' +
          '<line x1="21" y1="21" x2="16.65" y2="16.65"/>' +
          '<line x1="11" y1="8" x2="11" y2="14"/>' +
          '<line x1="8" y1="11" x2="14" y2="11"/>' +
          "</svg><span>Tap image to zoom</span>";

        hintBtn.addEventListener("click", function () {
          openLightbox(img);
        });

        zoomBar.appendChild(hintBtn);
        frame.appendChild(zoomBar);
      }
    });
  }
})();
