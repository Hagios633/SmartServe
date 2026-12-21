
from django import forms
from django.db.models.functions import Lower, Trim

from .models import (
    MenuCategory,
    MenuItem,
    ModifierGroup,
    ModifierOption,
)


class MenuCategoryForm(forms.ModelForm):
    class Meta:
        model = MenuCategory
        fields = [
            "name",
            "description",
            "sort_order",
            "is_active",
        ]

        widgets = {
            "name": forms.TextInput(attrs={
                "placeholder": "e.g. Main Meals",
            }),
            "description": forms.Textarea(attrs={
                "rows": 3,
                "placeholder": "Describe this category",
            }),
            "sort_order": forms.NumberInput(attrs={
                "min": 0,
            }),
        }

    def clean_name(self):
        name = self.cleaned_data["name"].strip()

        if not name:
            raise forms.ValidationError(
                "Category name is required."
            )

        return name


class MenuItemForm(forms.ModelForm):
    image_upload = forms.ImageField(
        required=False,
        label="Upload food photograph",
        help_text="JPG, JPEG, PNG or WEBP. Maximum size: 5 MB.",
        widget=forms.ClearableFileInput(attrs={
            "accept": "image/jpeg,image/png,image/webp",
        }),
    )

    single_price = forms.DecimalField(
        required=True,
        min_value=0,
        max_digits=10,
        decimal_places=2,
        label="Single price",
        widget=forms.NumberInput(attrs={
            "min": "0",
            "step": "0.01",
            "placeholder": "Enter Single price",
        }),
    )

    medium_price = forms.DecimalField(
        required=True,
        min_value=0,
        max_digits=10,
        decimal_places=2,
        label="Medium price",
        widget=forms.NumberInput(attrs={
            "min": "0",
            "step": "0.01",
            "placeholder": "Enter Medium price",
        }),
    )

    family_price = forms.DecimalField(
        required=True,
        min_value=0,
        max_digits=10,
        decimal_places=2,
        label="Family price",
        widget=forms.NumberInput(attrs={
            "min": "0",
            "step": "0.01",
            "placeholder": "Enter Family price",
        }),
    )

    class Meta:
        model = MenuItem
        fields = [
            "category",
            "name",
            "description",
            "sku",
            "single_price",
            "medium_price",
            "family_price",
            "image_url",
            "preparation_time_minutes",
            "sort_order",
            "is_active",
        ]

        widgets = {
            "category": forms.Select(),
            "name": forms.TextInput(attrs={
                "placeholder": "e.g. Jollof Rice with Chicken",
            }),
            "description": forms.Textarea(attrs={
                "rows": 3,
                "placeholder": "Describe the menu item",
            }),
            "sku": forms.TextInput(attrs={
                "placeholder": "Optional product code",
            }),
            "image_url": forms.URLInput(attrs={
                "placeholder": "https://example.com/image.jpg",
            }),
            "preparation_time_minutes": forms.NumberInput(attrs={
                "min": 0,
            }),
            "sort_order": forms.NumberInput(attrs={
                "min": 0,
            }),
        }

        labels = {
            "category": "Menu category",
            "name": "Menu item name",
            "description": "Description",
            "sku": "SKU / Product code",
            "image_url": "Image URL (optional)",
            "preparation_time_minutes": "Preparation time (minutes)",
            "sort_order": "Display order",
            "is_active": "Active menu item",
        }

    def __init__(self, *args, organization=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.organization = organization

        if organization is None:
            self.fields["category"].queryset = MenuCategory.objects.none()
        else:
            self.fields["category"].queryset = (
                MenuCategory.objects.filter(
                    organization=organization,
                    is_active=True,
                ).order_by("sort_order", "name")
            )

        selected_category_id = (
            self.data.get("category")
            if self.is_bound
            else getattr(self.instance, "category_id", None)
        )
        selected_category = None

        if selected_category_id and organization is not None:
            selected_category = MenuCategory.objects.filter(
                pk=selected_category_id,
                organization=organization,
            ).first()

        self.is_drink = bool(
            selected_category
            and selected_category.name.strip().casefold()
            == "drinks & beverages"
        )

        if self.is_drink:
            self.fields.pop("medium_price", None)
            self.fields.pop("family_price", None)

    def clean_image_upload(self):
        image = self.cleaned_data.get("image_upload")

        if image and image.size > 5 * 1024 * 1024:
            raise forms.ValidationError(
                "Image size cannot exceed 5 MB."
            )

        return image

    def clean_name(self):
        name = self.cleaned_data["name"].strip()

        if not name:
            raise forms.ValidationError(
                "Menu item name is required."
            )

        is_active = self.cleaned_data.get("is_active", True)
        if self.organization is not None and is_active:
            duplicates = MenuItem.objects.filter(
                organization=self.organization,
                is_active=True,
            ).alias(
                normalized_name=Lower(Trim("name")),
            ).filter(
                normalized_name=name.lower(),
            )
            if self.instance and self.instance.pk:
                duplicates = duplicates.exclude(pk=self.instance.pk)

            if duplicates.exists():
                raise forms.ValidationError(
                    "An active menu item with this name already exists "
                    "in this organization."
                )

        return name

    def save(self, commit=True):
        instance = super().save(commit=False)

        # Keep the legacy price field synchronized with Single.
        instance.price = self.cleaned_data["single_price"]

        if commit:
            instance.save()
            self.save_m2m()

        return instance


class ModifierGroupForm(forms.ModelForm):
    class Meta:
        model = ModifierGroup
        fields = [
            "name",
            "description",
            "pricing_type",
            "min_selections",
            "max_selections",
            "is_active",
        ]

        widgets = {
            "name": forms.TextInput(attrs={
                "placeholder": "e.g. Choose Your Size",
            }),
            "description": forms.Textarea(attrs={
                "rows": 2,
            }),
            "min_selections": forms.NumberInput(attrs={
                "min": 0,
            }),
            "max_selections": forms.NumberInput(attrs={
                "min": 0,
            }),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

        self.fields["pricing_type"].label = "Pricing method"
        self.fields["pricing_type"].help_text = (
            "Add-on Pricing adds option prices to the menu price. "
            "Fixed Package Pricing uses the selected package price "
            "instead of the menu item's normal price."
        )

    def clean(self):
        cleaned_data = super().clean()

        minimum = cleaned_data.get("min_selections")
        maximum = cleaned_data.get("max_selections")

        if minimum is not None and maximum is not None:
            if minimum < 0 or maximum < 0:
                raise forms.ValidationError(
                    "Selection limits cannot be negative."
                )

            if maximum < minimum:
                self.add_error(
                    "max_selections",
                    "Maximum selections cannot be less than minimum selections.",
                )

        pricing_type = cleaned_data.get("pricing_type")

        if pricing_type == ModifierGroup.PricingType.FIXED_PRICE:
            if minimum != 1:
                self.add_error(
                    "min_selections",
                    "A fixed package group must require exactly one selection.",
                )

            if maximum != 1:
                self.add_error(
                    "max_selections",
                    "A fixed package group must allow exactly one selection.",
                )

        return cleaned_data


class ModifierOptionForm(forms.ModelForm):
    def __init__(self, *args, modifier_group=None, **kwargs):
        super().__init__(*args, **kwargs)

        self.modifier_group = modifier_group

        if (
            modifier_group
            and modifier_group.pricing_type
            == ModifierGroup.PricingType.FIXED_PRICE
        ):
            self.fields["price_adjustment"].label = "Package price (GH₵)"
            self.fields["price_adjustment"].help_text = (
                "Enter the full selling price for this package. "
                "This replaces the menu item's normal price."
            )
            self.fields["price_adjustment"].widget.attrs["placeholder"] = (
                "e.g. 80.00"
            )
        else:
            self.fields["price_adjustment"].label = (
                "Additional price (GH₵)"
            )
            self.fields["price_adjustment"].help_text = (
                "This amount is added to the selected package or "
                "menu item's normal price."
            )

    class Meta:
        model = ModifierOption
        fields = [
            "name",
            "description",
            "price_adjustment",
            "sort_order",
            "is_available",
        ]

        widgets = {
            "name": forms.TextInput(attrs={
                "placeholder": "e.g. Extra Chicken or Family Package",
            }),
            "description": forms.Textarea(attrs={
                "rows": 2,
            }),
            "price_adjustment": forms.NumberInput(attrs={
                "min": "0",
                "step": "0.01",
                "placeholder": "0.00",
            }),
            "sort_order": forms.NumberInput(attrs={
                "min": 0,
            }),
        }

    def clean_price_adjustment(self):
        value = self.cleaned_data["price_adjustment"]

        if value < 0:
            raise forms.ValidationError(
                "Price cannot be negative."
            )

        if value.as_tuple().exponent < -2:
            raise forms.ValidationError(
                "Price cannot have more than two decimal places."
            )

        return value


class BranchMenuPriceForm(forms.Form):
    branch_single_price = forms.DecimalField(
        required=False,
        min_value=0,
        max_digits=10,
        decimal_places=2,
        label="Single price (GH₵)",
        widget=forms.NumberInput(attrs={
            "class": "form-control",
            "min": "0",
            "step": "0.01",
            "placeholder": "Use central Single price",
        }),
    )

    branch_medium_price = forms.DecimalField(
        required=False,
        min_value=0,
        max_digits=10,
        decimal_places=2,
        label="Medium price (GH₵)",
        widget=forms.NumberInput(attrs={
            "class": "form-control",
            "min": "0",
            "step": "0.01",
            "placeholder": "Use central Medium price",
        }),
    )


class BranchMenuPriceForm(forms.Form):
    branch_single_price = forms.DecimalField(
        required=False,
        min_value=0,
        max_digits=10,
        decimal_places=2,
        label="Single price (GH₵)",
        help_text="Leave blank to use the central Single price.",
        widget=forms.NumberInput(attrs={
            "class": "form-control",
            "min": "0",
            "step": "0.01",
            "placeholder": "Use central Single price",
        }),
    )

    branch_medium_price = forms.DecimalField(
        required=False,
        min_value=0,
        max_digits=10,
        decimal_places=2,
        label="Medium price (GH₵)",
        help_text="Leave blank to use the central Medium price.",
        widget=forms.NumberInput(attrs={
            "class": "form-control",
            "min": "0",
            "step": "0.01",
            "placeholder": "Use central Medium price",
        }),
    )

    branch_family_price = forms.DecimalField(
        required=False,
        min_value=0,
        max_digits=10,
        decimal_places=2,
        label="Family price (GH₵)",
        help_text="Leave blank to use the central Family price.",
        widget=forms.NumberInput(attrs={
            "class": "form-control",
            "min": "0",
            "step": "0.01",
            "placeholder": "Use central Family price",
        }),
    )



class BranchMenuAvailabilityForm(forms.Form):
    is_available = forms.BooleanField(
        required=False,
        initial=True,
        label="Available at this branch",
    )


class ModifierGroupAssignmentForm(forms.Form):
    menu_items = forms.ModelMultipleChoiceField(
        queryset=MenuItem.objects.none(),
        required=False,
        label="Assign to menu items",
        help_text=(
            "Select every menu item that should use this modifier group. "
            "You can select more than one."
        ),
        widget=forms.SelectMultiple(attrs={
            "class": "form-control",
            "size": 12,
        }),
    )

    def __init__(self, *args, organization, group, **kwargs):
        super().__init__(*args, **kwargs)

        self.fields["menu_items"].queryset = (
            MenuItem.objects.filter(
                organization=organization,
            ).order_by("name")
        )

        self.fields["menu_items"].initial = (
            group.menu_item_assignments.values_list(
                "menu_item_id",
                flat=True,
            )
        )
