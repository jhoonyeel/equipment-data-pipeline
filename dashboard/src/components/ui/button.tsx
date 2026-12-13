import * as React from 'react';
import { Slot } from '@radix-ui/react-slot';
import { cva, type VariantProps } from 'class-variance-authority';
import { cn } from '@/lib/utils';

const buttonVariants = cva(
  'inline-flex min-h-[38px] items-center justify-center gap-compact rounded-lg border border-transparent px-3.5 font-semibold whitespace-nowrap transition-colors disabled:cursor-not-allowed disabled:opacity-50',
  {
    variants: {
      variant: {
        default: 'bg-brand-1 text-white hover:bg-brand-2',
        outline: 'border-surface-4 bg-surface-1 text-ink-2 hover:bg-surface-3',
        ghost: 'bg-transparent text-ink-2 hover:bg-surface-3',
      },
      size: {
        default: '',
        sm: 'min-h-[30px] px-2.5 text-caption',
      },
    },
    defaultVariants: { variant: 'default', size: 'default' },
  },
);

type ButtonProps = React.ComponentProps<'button'> &
  VariantProps<typeof buttonVariants> & { asChild?: boolean };

function Button({ className, variant, size, asChild = false, ...props }: ButtonProps) {
  const Comp = asChild ? Slot : 'button';

  return <Comp className={cn(buttonVariants({ variant, size, className }))} {...props} />;
}

export { Button };
