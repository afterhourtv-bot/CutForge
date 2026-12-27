if ('serviceWorker' in navigator && window.isSecureContext) {
  window.addEventListener('load', () => {
    navigator.serviceWorker.register('./sw.js', {scope:'./'}).catch(error => {
      console.warn('CutForge sigue disponible en línea. No se pudo preparar el modo sin conexión.', error);
    });
  });
}
