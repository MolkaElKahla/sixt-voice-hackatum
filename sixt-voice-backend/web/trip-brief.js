/* On-demand trip brief drawer. Keeps the original booking summary and confirm flow intact. */
(() => {
  const toggle = document.getElementById("trip-brief-toggle");
  const drawer = document.getElementById("trip-brief");
  const backdrop = document.getElementById("trip-brief-backdrop");
  const close = document.getElementById("ticket-close");
  const label = document.getElementById("trip-brief-label");
  if (!toggle || !drawer || !backdrop || !close) return;

  let returnFocus = null;

  function syncLabel() {
    if (!label) return;
    const status = document.body.dataset.bookingState || "collecting";
    label.textContent = status === "awaiting_confirmation" ? "Review booking"
      : status === "confirmed" ? "Booking confirmed"
      : "Trip details";
  }
  syncLabel();
  new MutationObserver(syncLabel).observe(document.body, { attributes: true, attributeFilter: ["data-booking-state"] });

  function openDrawer() {
    returnFocus = document.activeElement;
    drawer.hidden = false;
    backdrop.hidden = false;
    drawer.setAttribute("aria-hidden", "false");
    toggle.setAttribute("aria-expanded", "true");
    document.body.classList.add("trip-brief-open");
    close.focus();
  }

  function closeDrawer() {
    drawer.hidden = true;
    backdrop.hidden = true;
    drawer.setAttribute("aria-hidden", "true");
    toggle.setAttribute("aria-expanded", "false");
    document.body.classList.remove("trip-brief-open");
    if (returnFocus && typeof returnFocus.focus === "function") returnFocus.focus();
  }

  toggle.addEventListener("click", () => {
    if (drawer.hidden) openDrawer();
    else closeDrawer();
  });
  close.addEventListener("click", closeDrawer);
  backdrop.addEventListener("click", closeDrawer);
  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape" && !drawer.hidden) closeDrawer();
  });
})();
