from django import forms

from apps.restaurants.models import Branch


class POSCheckoutForm(forms.Form):
    branch = forms.ModelChoiceField(
        queryset=Branch.objects.none(),
        empty_label="Select a branch",
        widget=forms.Select(attrs={"class": "form-control"}),
    )

    order_type = forms.ChoiceField(
        choices=[
            ("TAKEAWAY", "Takeaway"),
            ("DINE_IN", "Dine in"),
            ("DELIVERY", "Delivery"),
        ],
        initial="TAKEAWAY",
    )

    customer_name = forms.CharField(
        max_length=150,
        required=False,
    )

    customer_phone = forms.CharField(
        max_length=30,
        required=False,
    )

    table_number = forms.CharField(
        max_length=30,
        required=False,
    )

    delivery_address = forms.CharField(
        required=False,
        widget=forms.Textarea(attrs={"rows": 2}),
    )

    delivery_notes = forms.CharField(
        required=False,
        widget=forms.Textarea(attrs={"rows": 2}),
    )

    notes = forms.CharField(
        required=False,
        widget=forms.Textarea,
    )

    def __init__(self, *args, branches=None, **kwargs):
        super().__init__(*args, **kwargs)

        if branches is not None:
            self.fields["branch"].queryset = branches

    def clean(self):
        cleaned_data = super().clean()

        order_type = cleaned_data.get("order_type")
        table_number = (cleaned_data.get("table_number") or "").strip()
        delivery_address = (
            cleaned_data.get("delivery_address") or ""
        ).strip()

        if order_type == "DINE_IN" and not table_number:
            self.add_error(
                "table_number",
                "A table number is required for dine-in orders.",
            )

        if order_type == "DELIVERY" and not delivery_address:
            self.add_error(
                "delivery_address",
                "A delivery address is required for delivery orders.",
            )

        cleaned_data["table_number"] = table_number
        cleaned_data["delivery_address"] = delivery_address
        cleaned_data["delivery_notes"] = (
            cleaned_data.get("delivery_notes") or ""
        ).strip()

        return cleaned_data
