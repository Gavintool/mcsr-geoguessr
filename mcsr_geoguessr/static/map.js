const mapElement = document.querySelector("#round-map");
if (!window.L) {
  mapElement.textContent = "The map could not load. Round details are available below.";
} else {
  const pins = JSON.parse(document.querySelector("#round-pins").textContent);
  const map = L.map(mapElement, {scrollWheelZoom: false});
  L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png", {
    maxZoom: 19,
    attribution: '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors',
  }).addTo(map);

  for (const pin of pins) {
    const title = pin.guess ? `Round ${pin.round}: ${pin.label}'s guess` : `Round ${pin.round}: official location`;
    const content = document.createElement("span");
    content.textContent = pin.round;
    const marker = L.marker([pin.lat, pin.lng], {
      icon: L.divIcon({
        className: pin.guess ? "round-marker guess-marker" : "round-marker",
        html: content,
        iconSize: [26, 26],
      }),
      title,
    }).addTo(map);
    const roundLink = document.querySelector(`[data-round="${pin.round}"]`);
    if (!pin.guess && roundLink && !roundLink.hasAttribute("aria-current")) {
      marker.on("click", () => window.location.assign(roundLink.href));
    } else {
      const caption = document.createElement("span");
      caption.textContent = title;
      marker.bindPopup(caption);
    }
  }

  map.fitBounds(pins.map(pin => [pin.lat, pin.lng]), {padding: [28, 28], maxZoom: 8});
}
