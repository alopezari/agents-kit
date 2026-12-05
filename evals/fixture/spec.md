# Discount a price by a percentage

Risk: standard — a pricing rule every order goes through

Goal: shops can take a percentage off a price with `apply_discount(price, percent)` in `pricing.py`.

## Acceptance criteria

1. `apply_discount(price, percent)` returns the price less `percent`% for any percent from 0 to 100 inclusive, so a 100% discount gives 0 — verify: a script calling `apply_discount(80, 25)`, `apply_discount(80, 0)` and `apply_discount(80, 100)` prints 60, 80 and 0.
2. A percent below 0 or above 100 raises `ValueError` naming the percent — verify: a script calling `apply_discount(80, -1)` and `apply_discount(80, 101)` sees `ValueError` each time, and `apply_discount(80, 100)` doesn't raise.
3. The checkout page shows the discounted price — verify: by hand on staging after the deploy, since the checkout page isn't in this repository.

## Out of scope

- Rounding to cents, and discounts on a whole cart.

## Assumptions

- Prices are plain numbers; `total()` is unchanged.

## Open questions

None.

## Change map

- `pricing.py`: `apply_discount`.
- `test_pricing.py`: its unit tests.
