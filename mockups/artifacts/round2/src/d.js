// D: the right panel is a wall of pictures until a file is chosen. On a phone, today's files are the pictures.
V.draw = () => mini() ? sw() + chips() + days(some(), (l, d) => d === 'Today' ? cards(l) : rows(l))
  : two(chips() + list(), S.open ? `<div class="d-open">${backTo('All previews')}${reader(byId(S.open))}</div>` : cards(some()), S.open ? 'f-' + S.open : 'board');
V.over = () => S.open ? reading(byId(S.open)) : '';
boot('d');
