function alignPhotoCanvas(stage, image, canvas) {
  const stageRect = stage.getBoundingClientRect();
  const imageRect = image.getBoundingClientRect();
  if (!image.naturalWidth || !image.naturalHeight || !imageRect.width || !imageRect.height) return false;

  const scale = Math.min(imageRect.width / image.naturalWidth, imageRect.height / image.naturalHeight);
  const width = image.naturalWidth * scale;
  const height = image.naturalHeight * scale;
  canvas.style.inset = 'auto';
  canvas.style.left = `${imageRect.left - stageRect.left + (imageRect.width - width) / 2}px`;
  canvas.style.top = `${imageRect.top - stageRect.top + (imageRect.height - height) / 2}px`;
  canvas.style.width = `${width}px`;
  canvas.style.height = `${height}px`;
  canvas.width = Math.max(1, Math.round(width));
  canvas.height = Math.max(1, Math.round(height));
  return true;
}

document.querySelectorAll('.detail-stage[data-boxes], .history-stage[data-boxes]').forEach(stage => {
  const image = stage.querySelector('img');
  const canvas = stage.querySelector('canvas');
  const boxes = JSON.parse(stage.dataset.boxes);
  if (!boxes.length) return;

  const draw = () => {
    if (!alignPhotoCanvas(stage, image, canvas)) return;
    const context = canvas.getContext('2d');
    context.strokeStyle = '#ff746b';
    context.lineWidth = 3;
    boxes.forEach(box => context.strokeRect(
      box.x * canvas.width, box.y * canvas.height, box.width * canvas.width, box.height * canvas.height,
    ));
  };

  image.addEventListener('load', draw);
  new ResizeObserver(draw).observe(stage);
  draw();
});
