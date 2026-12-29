// A missing file or blocked request leaves the local monogram in place.
document.querySelectorAll('.fm-logo img').forEach(image => {
  const reveal = () => { image.hidden = false; };
  if (image.complete) {
    if (image.naturalWidth) reveal();
  } else {
    image.addEventListener('load', reveal, {once: true});
  }
});
