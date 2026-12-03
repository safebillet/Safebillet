// Calcule le total de la commande pendant que le client choisit ses billets.
(function () {
  var total = document.getElementById('total');
  if (!total) return;
  var inputs = Array.prototype.slice.call(document.querySelectorAll('input[data-price]'));
  var currency = total.getAttribute('data-currency');
  var decimals = currency === 'GNF' ? 0 : 2;
  var lang = document.documentElement.lang === 'en' ? 'en' : 'fr';

  function format(minor) {
    var value = minor / Math.pow(10, decimals);
    var text = value.toLocaleString(lang === 'en' ? 'en-US' : 'fr-FR', {
      minimumFractionDigits: decimals,
      maximumFractionDigits: decimals
    });
    if (currency === 'GNF') return text + ' GNF';
    var symbol = currency === 'EUR' ? '€' : '$';
    return lang === 'en' ? symbol + text : text + ' ' + symbol;
  }

  function update() {
    var sum = 0;
    inputs.forEach(function (input) {
      var qty = parseInt(input.value, 10);
      if (!isNaN(qty) && qty > 0) sum += qty * parseInt(input.getAttribute('data-price'), 10);
    });
    total.textContent = format(sum);
  }

  inputs.forEach(function (input) { input.addEventListener('input', update); });
  update();
})();
