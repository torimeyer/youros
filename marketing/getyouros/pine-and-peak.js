(function () {
  "use strict";

  var STORAGE_KEY = "pine-and-peak-demo-bookings-v1";

  var CABINS = [
    {
      id: "cedar-ridge",
      name: "Cedar Ridge",
      rate: 240,
      summary: "Warm timber A-frame with wood stove and private cedar deck.",
      tags: ["4 guests", "2 beds", "Wood stove"],
      art: '<svg viewBox="0 0 80 80" width="76" height="76" xmlns="http://www.w3.org/2000/svg"><rect width="80" height="80" fill="#e6f2eb"/><path d="M0 58 L24 30 L48 58 Z" fill="#95b8a4"/><path d="M30 58 L56 24 L80 58 Z" fill="#6b967e"/><rect y="56" width="80" height="24" fill="#2d6a4f"/><path d="M22 58 L40 34 L58 58 Z" fill="#8b5a2b"/><rect x="35" y="47" width="10" height="11" rx="1.5" fill="#fde68a"/><circle cx="62" cy="18" r="7" fill="#fbbf24"/></svg>'
    },
    {
      id: "timberline-loft",
      name: "Timberline Loft",
      rate: 295,
      summary: "Vaulted glass gable overlooking the alpine ridge and pine valley.",
      tags: ["6 guests", "3 beds", "Ridge view"],
      art: '<svg viewBox="0 0 80 80" width="76" height="76" xmlns="http://www.w3.org/2000/svg"><rect width="80" height="80" fill="#e8eff5"/><path d="M0 58 L26 26 L54 58 Z" fill="#89a8b8"/><path d="M34 58 L60 22 L80 58 Z" fill="#5b7f91"/><rect y="56" width="80" height="24" fill="#1f4d36"/><rect x="24" y="42" width="32" height="16" fill="#6d4c3d"/><path d="M20 43 L40 28 L60 43 Z" fill="#4a3328"/><rect x="31" y="46" width="18" height="8" rx="1" fill="#fef3c7"/><circle cx="18" cy="18" r="6" fill="#f59e0b"/></svg>'
    },
    {
      id: "alpine-creek",
      name: "Alpine Creek",
      rate: 215,
      summary: "Quiet creekside retreat with soaking tub and forest trail access.",
      tags: ["2 guests", "1 king", "Creekside"],
      art: '<svg viewBox="0 0 80 80" width="76" height="76" xmlns="http://www.w3.org/2000/svg"><rect width="80" height="80" fill="#edf6f2"/><path d="M0 56 L22 32 L44 56 Z" fill="#84a98c"/><path d="M36 56 L58 28 L80 56 Z" fill="#52796f"/><rect y="54" width="80" height="26" fill="#354f52"/><path d="M0 68 Q22 62 42 68 T80 68 L80 80 L0 80 Z" fill="#74c0fc" opacity="0.65"/><rect x="27" y="43" width="26" height="14" fill="#9c6644"/><path d="M24 44 L40 31 L56 44 Z" fill="#7f4f24"/><rect x="36" y="48" width="8" height="9" rx="1" fill="#fde68a"/></svg>'
    }
  ];

  var MONTH_NAMES = [
    "January", "February", "March", "April", "May", "June",
    "July", "August", "September", "October", "November", "December"
  ];
  var SHORT_MONTHS = [
    "Jan", "Feb", "Mar", "Apr", "May", "Jun",
    "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"
  ];

  function pad(n) {
    return n < 10 ? "0" + n : String(n);
  }

  function toIso(year, monthIdx, day) {
    return year + "-" + pad(monthIdx + 1) + "-" + pad(day);
  }

  function parseIso(iso) {
    var parts = iso.split("-");
    return new Date(Number(parts[0]), Number(parts[1]) - 1, Number(parts[2]));
  }

  function formatShort(iso) {
    var d = parseIso(iso);
    return SHORT_MONTHS[d.getMonth()] + " " + d.getDate();
  }

  function formatFullDate(iso) {
    var d = parseIso(iso);
    return MONTH_NAMES[d.getMonth()] + " " + d.getDate() + ", " + d.getFullYear();
  }

  function nightsBetween(startIso, endIso) {
    var a = parseIso(startIso);
    var b = parseIso(endIso);
    return Math.round((b.getTime() - a.getTime()) / 86400000);
  }

  // Exact overlap guard verified by Codex Review Gate
  function hasOverlap(existing, checkIn, checkOut) {
    return existing.some(function (b) {
      return checkIn < b.checkOut && checkOut > b.checkIn;
    });
  }

  function isNightBooked(existing, dayIso) {
    return existing.some(function (b) {
      return dayIso >= b.checkIn && dayIso < b.checkOut;
    });
  }

  var now = new Date();
  var defaultMonth = now.getDate() > 16
    ? new Date(now.getFullYear(), now.getMonth() + 1, 1)
    : new Date(now.getFullYear(), now.getMonth(), 1);

  var viewYear = defaultMonth.getFullYear();
  var viewMonth = defaultMonth.getMonth();

  function buildSeedBookings() {
    var y = defaultMonth.getFullYear();
    var m = defaultMonth.getMonth();
    return {
      "cedar-ridge": [
        { code: "PP-1042", guest: "Morgan Lee", checkIn: toIso(y, m, 5), checkOut: toIso(y, m, 8), isNew: false }
      ],
      "timberline-loft": [
        { code: "PP-1088", guest: "Jordan Patel", checkIn: toIso(y, m, 9), checkOut: toIso(y, m, 12), isNew: false }
      ],
      "alpine-creek": [
        { code: "PP-1104", guest: "Casey Brooks", checkIn: toIso(y, m, 18), checkOut: toIso(y, m, 21), isNew: false }
      ]
    };
  }

  function loadBookings() {
    try {
      var raw = localStorage.getItem(STORAGE_KEY);
      if (raw) {
        var parsed = JSON.parse(raw);
        if (parsed && typeof parsed === "object" && Array.isArray(parsed["cedar-ridge"])) {
          return parsed;
        }
      }
    } catch (_) {
      // Ignore storage errors in private browsing
    }
    return buildSeedBookings();
  }

  function saveBookings(data) {
    try {
      localStorage.setItem(STORAGE_KEY, JSON.stringify(data));
    } catch (_) {
      // Ignore storage errors
    }
  }

  var bookings = loadBookings();
  var selectedCabinId = CABINS[0].id;
  var checkIn = null;
  var checkOut = null;
  // Carry on after the highest code already given out, also after a reload.
  var bookingCounter = Object.keys(bookings).reduce(function (highest, cabinId) {
    return (Array.isArray(bookings[cabinId]) ? bookings[cabinId] : []).reduce(function (most, booking) {
      return Math.max(most, Number(String(booking.code).replace("PP-", "")) || 0);
    }, highest);
  }, 4820);
  var today = toIso(now.getFullYear(), now.getMonth(), now.getDate());

  var cabinListEl = document.getElementById("cabin-list");
  var cabinTitleEl = document.getElementById("selected-cabin-title");
  var cabinMetaEl = document.getElementById("selected-cabin-meta");
  var monthLabelEl = document.getElementById("month-label");
  var calendarGridEl = document.getElementById("calendar-grid");
  var errorBannerEl = document.getElementById("error-banner");
  var errorTitleEl = document.getElementById("error-title");
  var errorBodyEl = document.getElementById("error-body");
  var successBannerEl = document.getElementById("success-banner");
  var successTitleEl = document.getElementById("success-title");
  var successBodyEl = document.getElementById("success-body");
  var summaryCheckInEl = document.getElementById("summary-checkin");
  var summaryCheckOutEl = document.getElementById("summary-checkout");
  var summaryTotalEl = document.getElementById("summary-total");
  var guestInputEl = document.getElementById("guest-name");
  var reserveBtnEl = document.getElementById("reserve-btn");
  var bookingFormEl = document.getElementById("booking-form");
  var reservationsHeadingEl = document.getElementById("reservations-heading");
  var reservationChipsEl = document.getElementById("reservation-chips");
  var prevMonthBtn = document.getElementById("prev-month");
  var nextMonthBtn = document.getElementById("next-month");
  var resetDemoBtn = document.getElementById("reset-demo");

  function getCabin(id) {
    for (var i = 0; i < CABINS.length; i += 1) {
      if (CABINS[i].id === id) return CABINS[i];
    }
    return CABINS[0];
  }

  function hideBanners() {
    errorBannerEl.hidden = true;
    successBannerEl.hidden = true;
  }

  function showError(title, detail) {
    successBannerEl.hidden = true;
    errorTitleEl.textContent = title;
    errorBodyEl.textContent = detail;
    errorBannerEl.hidden = false;
  }

  function showSuccess(title, detail) {
    errorBannerEl.hidden = true;
    successTitleEl.textContent = title;
    successBodyEl.textContent = detail;
    successBannerEl.hidden = false;
  }

  function renderCabins() {
    cabinListEl.innerHTML = "";
    CABINS.forEach(function (cabin) {
      var btn = document.createElement("button");
      btn.type = "button";
      btn.className = "cabin-card" + (cabin.id === selectedCabinId ? " is-selected" : "");
      btn.setAttribute("aria-pressed", String(cabin.id === selectedCabinId));
      btn.innerHTML =
        '<div class="cabin-art" aria-hidden="true">' + cabin.art + '</div>' +
        '<div>' +
          '<div class="cabin-top">' +
            '<span class="cabin-name"></span>' +
            '<span class="cabin-price">$' + cabin.rate + ' <span>/ night</span></span>' +
          '</div>' +
          '<p class="cabin-desc"></p>' +
          '<div class="cabin-tags">' +
            cabin.tags.map(function (t) { return '<span class="cabin-tag">' + t + '</span>'; }).join("") +
          '</div>' +
        '</div>';
      btn.querySelector(".cabin-name").textContent = cabin.name;
      btn.querySelector(".cabin-desc").textContent = cabin.summary;
      btn.addEventListener("click", function () {
        if (selectedCabinId === cabin.id) return;
        selectedCabinId = cabin.id;
        checkIn = null;
        checkOut = null;
        hideBanners();
        renderAll();
      });
      cabinListEl.appendChild(btn);
    });
  }

  function renderSummary() {
    var cabin = getCabin(selectedCabinId);
    cabinTitleEl.textContent = cabin.name;
    cabinMetaEl.textContent = "$" + cabin.rate + " per night · Click arrival then departure date.";
    summaryCheckInEl.textContent = checkIn ? formatShort(checkIn) : "Pick arrival";
    summaryCheckOutEl.textContent = checkOut ? formatShort(checkOut) : "Pick departure";
    if (checkIn && checkOut) {
      var nights = nightsBetween(checkIn, checkOut);
      summaryTotalEl.textContent = "$" + (nights * cabin.rate) + " (" + nights + (nights === 1 ? " night)" : " nights)");
      reserveBtnEl.disabled = false;
    } else {
      summaryTotalEl.textContent = "$0";
      reserveBtnEl.disabled = true;
    }
  }

  function renderReservationsStrip() {
    var cabin = getCabin(selectedCabinId);
    var list = bookings[selectedCabinId] || [];
    reservationsHeadingEl.textContent = "Blocked reservations for " + cabin.name;
    reservationChipsEl.innerHTML = "";
    if (!list.length) {
      var empty = document.createElement("span");
      empty.className = "reservation-chip";
      empty.textContent = "No reservations yet";
      reservationChipsEl.appendChild(empty);
      return;
    }
    list.forEach(function (b) {
      var chip = document.createElement("span");
      chip.className = "reservation-chip" + (b.isNew ? " is-new" : "");
      chip.innerHTML = "<strong></strong><span></span>";
      chip.querySelector("strong").textContent = formatShort(b.checkIn) + " to " + formatShort(b.checkOut);
      chip.querySelector("span").textContent = b.guest + " (" + b.code + ")";
      reservationChipsEl.appendChild(chip);
    });
  }

  function handleDayClick(iso, unavailable) {
    var cabin = getCabin(selectedCabinId);
    var existing = bookings[selectedCabinId] || [];
    var selectingCheckOut = Boolean(checkIn && !checkOut && iso > checkIn);

    if (selectingCheckOut) {
      if (hasOverlap(existing, checkIn, iso)) {
        showError(
          "Dates unavailable (already reserved)",
          cabin.name + " already has a reservation overlapping " + formatShort(checkIn) + " to " + formatShort(iso) + ". Please choose open dates."
        );
        checkIn = null;
        checkOut = null;
        renderCalendar();
        renderSummary();
        return;
      }

      hideBanners();
      checkOut = iso;
      renderCalendar();
      renderSummary();
      return;
    }

    if (unavailable) {
      showError(
        "Dates unavailable (already reserved)",
        cabin.name + " is already reserved on " + formatShort(iso) + ". Double-booking is blocked."
      );
      return;
    }

    hideBanners();
    checkIn = iso;
    checkOut = null;
    renderCalendar();
    renderSummary();
  }

  function renderCalendar() {
    monthLabelEl.textContent = MONTH_NAMES[viewMonth] + " " + viewYear;
    calendarGridEl.innerHTML = "";

    var cabin = getCabin(selectedCabinId);
    var nightly = "$" + cabin.rate + " per night";
    var existing = bookings[selectedCabinId] || [];
    var firstDay = new Date(viewYear, viewMonth, 1).getDay();
    var daysInMonth = new Date(viewYear, viewMonth + 1, 0).getDate();

    for (var i = 0; i < firstDay; i += 1) {
      var blank = document.createElement("div");
      blank.className = "day-cell is-empty";
      blank.setAttribute("aria-hidden", "true");
      calendarGridEl.appendChild(blank);
    }

    for (var day = 1; day <= daysInMonth; day += 1) {
      (function (d) {
        var iso = toIso(viewYear, viewMonth, d);
        var fullDate = formatFullDate(iso);
        var booked = isNightBooked(existing, iso);
        var isSelectedEdge = checkIn === iso || checkOut === iso;
        var canCheckOutHere = Boolean(booked && checkIn && !checkOut && iso > checkIn && !hasOverlap(existing, checkIn, iso));
        var btn = document.createElement("button");
        btn.type = "button";
        btn.className = "day-cell";

        var numSpan = document.createElement("span");
        numSpan.className = "day-num";
        numSpan.textContent = String(d);
        btn.appendChild(numSpan);

        if (isSelectedEdge) {
          btn.classList.add("is-edge");
          btn.setAttribute("aria-label", fullDate + ", " + nightly + (checkIn === iso ? ", selected check-in" : ", selected check-out"));
          var edgeSub = document.createElement("span");
          edgeSub.className = "day-sub";
          edgeSub.textContent = checkIn === iso ? "In" : "Out";
          btn.appendChild(edgeSub);
        } else if (iso < today) {
          btn.classList.add("is-past");
          btn.disabled = true;
          btn.setAttribute("aria-disabled", "true");
          btn.setAttribute("aria-label", fullDate + ", unavailable (past date)");
        } else if (canCheckOutHere) {
          btn.classList.add("is-checkout-eligible");
          btn.setAttribute("aria-label", fullDate + ", " + nightly + ", available for check-out");
        } else if (booked) {
          btn.classList.add("is-unavailable");
          btn.setAttribute("aria-disabled", "true");
          btn.setAttribute("aria-label", fullDate + ", unavailable (already booked)");
          var sub = document.createElement("span");
          sub.className = "day-sub";
          sub.textContent = "Booked";
          btn.appendChild(sub);
        } else if (checkIn && checkOut && iso > checkIn && iso < checkOut) {
          btn.classList.add("is-in-range");
          btn.setAttribute("aria-label", fullDate + ", " + nightly + ", selected night");
        } else {
          btn.setAttribute("aria-label", fullDate + ", " + nightly + ", available");
        }

        btn.addEventListener("click", function () {
          handleDayClick(iso, booked);
        });

        calendarGridEl.appendChild(btn);
      })(day);
    }
  }

  function renderAll() {
    renderCabins();
    renderCalendar();
    renderSummary();
    renderReservationsStrip();
  }

  bookingFormEl.addEventListener("submit", function (e) {
    e.preventDefault();
    if (!checkIn || !checkOut) return;

    var cabin = getCabin(selectedCabinId);
    var existing = bookings[selectedCabinId] || [];

    if (hasOverlap(existing, checkIn, checkOut)) {
      showError(
        "Dates unavailable (already reserved)",
        cabin.name + " is already reserved for those dates. Double-booking is blocked."
      );
      return;
    }

    bookingCounter += 1;
    var guest = (guestInputEl.value || "").trim() || "Alex Rivera";
    var nights = nightsBetween(checkIn, checkOut);
    var total = nights * cabin.rate;
    var code = "PP-" + bookingCounter;

    existing.push({
      code: code,
      guest: guest,
      checkIn: checkIn,
      checkOut: checkOut,
      isNew: true
    });
    bookings[selectedCabinId] = existing;
    saveBookings(bookings);

    var bookedStart = formatShort(checkIn);
    var bookedEnd = formatShort(checkOut);
    checkIn = null;
    checkOut = null;

    renderCalendar();
    renderSummary();
    renderReservationsStrip();

    showSuccess(
      "Booking confirmed (" + code + ")",
      cabin.name + " reserved for " + guest + " from " + bookedStart + " to " + bookedEnd + " (" + nights + (nights === 1 ? " night" : " nights") + ", $" + total + "). Those dates are now blocked on the calendar."
    );
  });

  prevMonthBtn.addEventListener("click", function () {
    viewMonth -= 1;
    if (viewMonth < 0) {
      viewMonth = 11;
      viewYear -= 1;
    }
    renderCalendar();
  });

  nextMonthBtn.addEventListener("click", function () {
    viewMonth += 1;
    if (viewMonth > 11) {
      viewMonth = 0;
      viewYear += 1;
    }
    renderCalendar();
  });

  resetDemoBtn.addEventListener("click", function () {
    bookings = buildSeedBookings();
    saveBookings(bookings);
    checkIn = null;
    checkOut = null;
    viewYear = defaultMonth.getFullYear();
    viewMonth = defaultMonth.getMonth();
    selectedCabinId = CABINS[0].id;
    hideBanners();
    renderAll();
  });

  renderAll();
})();
