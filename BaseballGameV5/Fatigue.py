import math

# Endurance above the knee is worth only a fraction of a point each for
# pitch drain. Without this the drain reaches zero at 116.67 endurance and a
# 110-rated starter loses ~17 energy over 100 pitches, so he can start again
# the next day. Ratings at or below the knee drain exactly as before.
ENDURANCE_KNEE = 80.0
ENDURANCE_ABOVE_KNEE_VALUE = 0.2
# Backstop so the drain can never reach zero or go negative. It only binds
# above ~180 endurance, far past any real rating.
MIN_ENERGY_STEP = 0.5


def effective_endurance(pendurance):
    if pendurance <= ENDURANCE_KNEE:
        return pendurance
    return ENDURANCE_KNEE + (pendurance - ENDURANCE_KNEE) * ENDURANCE_ABOVE_KNEE_VALUE


def TickEnergy(baseline, player):
    max = 3.16227766
    mod = effective_endurance(player.pendurance) / 50
    energy_mod = (1-mod) * baseline.energytickcap
    calcedenergystep = baseline.energystep + energy_mod
    if calcedenergystep < MIN_ENERGY_STEP:  # `max` is a local name here
        calcedenergystep = MIN_ENERGY_STEP
    player.energy = player.energy - (player.energy*(calcedenergystep*.01))
    player.abilitymodifierscore = (math.sqrt(math.sqrt(player.energy))/max)


def TickBatterEnergy(player):
    max = 3.16227766
    player.energy = player.energy - 1.0
    if player.energy < 0:
        player.energy = 0
    player.abilitymodifierscore = (math.sqrt(math.sqrt(player.energy))/max)

def TickDefenderEnergy(player):
    max = 3.16227766
    player.energy = player.energy - 0.35
    if player.energy < 0:
        player.energy = 0
    player.abilitymodifierscore = (math.sqrt(math.sqrt(player.energy))/max)

def Injury():
    pass
