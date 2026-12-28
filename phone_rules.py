"""Which node values send a phone or Alexa alert."""
TITLE = 'VeSync-Levoit'
QUIET = ('filter',)
DELAY = {'connection': 10}   # minutes a connection must stay lost before the alert (setting alert_delay_minutes)
# (nodedef, driver, label, bad values or 'count' or 'new', words, good values)
RULES = [
    ('vshumid', 'GV1', 'water', {1}, {1: 'is low', 0: 'filled'}, (0,)),
    ('vshumid', 'GV18', 'humidity', {1}, {1: 'is high', 0: 'normal'}, (0,)),
    ('vshumid', 'GV6', 'filter', {0, 1, 5, 10}, {0: 'life is 0%', 1: 'life is 1%', 5: 'life is 5%', 10: 'life is 10%'}, range(11, 101)),
    ('vspurifier', 'GV6', 'filter', {0, 1, 5, 10}, {0: 'life is 0%', 1: 'life is 1%', 5: 'life is 5%', 10: 'life is 10%'}, range(11, 101)),
    ('vspurifier', 'GV5', 'air quality', {4}, {4: 'is poor', 2: 'good', 1: 'excellent', 3: 'moderate'}, (1, 2)),
    ('vspurifier', 'GV2', 'connection', {0}, {0: 'lost', 1: 'online'}, (1,)),
    ('vshumid', 'GV2', 'connection', {0}, {0: 'lost', 1: 'online'}, (1,)),
]
