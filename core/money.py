from decimal import Decimal, ROUND_HALF_UP


def format_inr(paise: int | None) -> str:
    """Format integer paise using Indian numbering conventions (en-IN)."""
    if paise is None:
        return ''
    negative = paise < 0
    abs_paise = abs(int(paise))
    rupees, rem_paise = divmod(abs_paise, 100)
    rupee_str = str(rupees)
    if len(rupee_str) > 3:
        last_three = rupee_str[-3:]
        rest = rupee_str[:-3]
        groups = []
        while len(rest) > 2:
            groups.insert(0, rest[-2:])
            rest = rest[:-2]
        if rest:
            groups.insert(0, rest)
        formatted = ','.join(groups) + ',' + last_three
    else:
        formatted = rupee_str
    sign = '-' if negative else ''
    if rem_paise:
        return f'{sign}₹{formatted}.{rem_paise:02d}'
    return f'{sign}₹{formatted}'


def paise_to_rupees_str(paise: int | None) -> str:
    if paise is None:
        return ''
    d = (Decimal(int(paise)) / Decimal(100)).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
    return format(d, 'f')


def rupees_to_paise(value) -> int:
    d = Decimal(str(value)).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
    return int(d * 100)


def format_weight(grams: int) -> str:
    grams = int(grams)
    if grams >= 1000 and grams % 1000 == 0:
        return f'{grams // 1000} kg'
    if grams >= 1000:
        kg = (Decimal(grams) / Decimal(1000)).normalize()
        return f'{kg:f} kg'
    return f'{grams} g'
