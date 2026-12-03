// Espace organisateur : confirmations, catégories de billets, sélecteurs.
(function () {
  // Demande confirmation avant les actions importantes.
  document.addEventListener('click', function (event) {
    var el = event.target.closest('[data-confirm]');
    if (el && !window.confirm(el.getAttribute('data-confirm'))) {
      event.preventDefault();
    }
  });

  // Les sélecteurs marqués data-autosubmit rechargent la page au changement.
  Array.prototype.forEach.call(document.querySelectorAll('[data-autosubmit]'), function (el) {
    el.addEventListener('change', function () { if (el.form) el.form.submit(); });
  });

  // Catégories de billets : ajout et retrait de lignes.
  var list = document.getElementById('cats');
  var template = document.getElementById('cat-template');
  var addButton = document.getElementById('add-cat');
  if (!list || !template || !addButton) return;

  function visibleRows() {
    return Array.prototype.filter.call(list.querySelectorAll('[data-cat]'), function (row) { return !row.hidden; });
  }

  addButton.addEventListener('click', function () {
    if (visibleRows().length >= 8) return;
    list.appendChild(template.content.cloneNode(true));
    var inputs = list.querySelectorAll('[data-cat]:last-child input[name="cat_name"]');
    if (inputs.length) inputs[0].focus();
  });

  list.addEventListener('click', function (event) {
    var button = event.target.closest('[data-remove]');
    if (!button) return;
    var row = button.closest('[data-cat]');
    // On vide les champs et on cache la ligne : le serveur ignore les lignes vides
    // (et retire la catégorie si elle n'a aucune commande).
    Array.prototype.forEach.call(row.querySelectorAll('input[type="text"]'), function (input) { input.value = ''; });
    row.hidden = true;
  });
})();
