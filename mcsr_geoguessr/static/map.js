const mapElement = document.querySelector("#round-map");
if (!window.L) {
  mapElement.textContent = "The map could not load. Round details are available below.";
} else {
  const pins = JSON.parse(document.querySelector("#round-pins").textContent);
  const map = L.map(mapElement, {scrollWheelZoom: true});
  if (pins.length) {
    map.fitBounds(pins.map(pin => [pin.lat, pin.lng]), {padding: [28, 28], maxZoom: 8});
  } else {
    map.setView([0, 0], 2);
  }
  L.tileLayer("https://{s}.basemaps.cartocdn.com/rastertiles/voyager/{z}/{x}/{y}{r}.png", {
    subdomains: "abcd",
    maxZoom: 20,
    attribution: '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors &copy; <a href="https://carto.com/attributions">CARTO</a>',
  }).addTo(map);

  for (const pin of pins) {
    const title = pin.guess ? `Round ${pin.round}: ${pin.label}'s guess` : `Round ${pin.round}: official location`;
    const content = document.createElement("div");
    content.innerHTML = '<svg viewBox="0 0 28 36" aria-hidden="true"><path d="M14 35C11 30 1 22 1 14a13 13 0 1 1 26 0c0 8-10 16-13 21Z"/></svg>';
    const number = document.createElement("span");
    number.textContent = pin.round;
    content.append(number);
    const marker = L.marker([pin.lat, pin.lng], {
      icon: L.divIcon({
        className: pin.guess ? "round-marker guess-marker" : "round-marker",
        html: content,
        iconSize: [28, 36],
        iconAnchor: [14, 35],
        popupAnchor: [0, -32],
      }),
      title,
    });
    const openMaps = () => window.open(pin.maps, "_blank", "noopener,noreferrer");
    marker.on("click", openMaps);
    marker.on("add", () => {
      const icon = marker.getElement();
      if (!icon) return;
      icon.setAttribute("aria-label", title + " (opens Google Maps in a new tab)");
      icon.addEventListener("keydown", event => {
        if (event.key !== "Enter" && event.key !== " ") return;
        event.preventDefault();
        if (event.repeat) return;
        openMaps();
        marker.openPopup();
      });
    });

    const roundLink = document.querySelector(`[data-round="${pin.round}"]`);
    const caption = document.createElement("div");
    caption.textContent = title;
    if (!pin.guess && roundLink && !roundLink.hasAttribute("aria-current")) {
      const inspect = document.createElement("a");
      inspect.href = roundLink.href;
      inspect.textContent = "Inspect round";
      caption.append(document.createElement("br"), inspect);
    }
    marker.bindPopup(caption).addTo(map);
  }

  requestAnimationFrame(() => map.invalidateSize({pan: false}));
}
