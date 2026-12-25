.section .text.card_boot_entry,"ax",%progbits
.global fx_card_boot_entry
fx_card_boot_entry:
    b fx_card_boot_dispatch
.text
.global fx_card_boot_original
fx_card_boot_original:
    .inst {first_boot_word}
    b fx_card_boot_continue
